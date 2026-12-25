"""Command line: `bom-validator serve` opens the form, `bom-validator run` runs one request."""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from .config import Settings
from .llm import PROVIDERS, AgentError, Handoff, connect
from .orchestrator import NoReadableBom, Request, Upload, run


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bom-validator", description="Validate data center BOMs before quoting.")
    parser.add_argument("--config", help="settings file (see src/bom_validator/data/settings.toml)")
    parser.add_argument("--provider", choices=PROVIDERS, help="language model provider (default: the one in the settings)")
    parser.add_argument("--model", help="model name, or the deployment name for Azure OpenAI")
    parser.add_argument("--base-url", help="address of an Azure OpenAI or OpenAI-compatible endpoint")
    commands = parser.add_subparsers(dest="command", required=True)

    serve = commands.add_parser("serve", help="open the upload form on this computer")
    serve.add_argument("--port", type=int, default=8080)
    serve.add_argument("--output", type=Path, default=Path("output"))

    r = commands.add_parser("run", help="run one request")
    r.add_argument("bom", nargs="+", type=Path, help="1 to 10 BOM files (.xlsx, .csv or .pdf), the primary one first")
    r.add_argument("--region", required=True, help="deployment country or region")
    r.add_argument("--context", default="", help="customer vertical, use case or other context")
    r.add_argument("--rfq", type=Path, help="requirements file to compare with (RFQ, RFP or tender)")
    r.add_argument("--supporting", nargs="*", type=Path, default=[], help="up to 3 supporting documents")
    r.add_argument("--visualize", action="store_true", help="make the interactive HTML page")
    r.add_argument("--present", action="store_true", help="also make the PowerPoint and PDF (implies --visualize)")
    r.add_argument("--offline", action="store_true", help="use only the fixed rules and send nothing to a language model")
    r.add_argument("--handoff", type=Path, metavar="FOLDER",
                   help="for AI assistants: write the questions to FOLDER and read your answers from it, instead of calling a provider")
    r.add_argument("--allow-marked", action="store_true",
                   help="allow files marked confidential to be sent to the language model")
    r.add_argument("--output", type=Path, default=Path("output"))
    args = parser.parse_args(argv)

    try:
        settings = Settings.load(args.config)
        if args.provider and args.provider != settings.provider:  # another provider's model and address do not apply
            settings = replace(settings, provider=args.provider, model="", base_url="", effort="")
        settings = replace(settings, model=args.model or settings.model, base_url=args.base_url or settings.base_url)
    except (OSError, ValueError, TypeError) as exc:
        parser.error(f"settings: {exc}")
    if args.command == "serve":
        from .web import create_app

        print(f"Open http://127.0.0.1:{args.port} (press Ctrl+C to stop)")
        create_app(settings, args.output).run(host="127.0.0.1", port=args.port, threaded=True)
        return 0

    files = [*args.bom, *args.supporting, *([args.rfq] if args.rfq else [])]
    if absent := [str(f) for f in files if not f.is_file()]:
        parser.error(f"file not found: {', '.join(absent)}")
    request = Request(
        boms=[Upload.of(p) for p in args.bom], region=args.region, context=args.context,
        requirements=Upload.of(args.rfq) if args.rfq else None, compare=bool(args.rfq),
        visualize=args.visualize or args.present, present=args.present,
        supporting=[Upload.of(p) for p in args.supporting], allow_marked=args.allow_marked,
    )
    folder = args.output / datetime.now().strftime("%Y%m%d-%H%M%S")
    try:
        llm = None if args.offline else Handoff(args.handoff) if args.handoff else connect(settings)
        result = run(request, settings, folder, llm, print)
    except (AgentError, NoReadableBom, ValueError) as exc:
        print(f"Error: {exc}. Add --offline to run without a language model." if isinstance(exc, AgentError) else f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"\nInternal report: {folder / 'internal' / 'report.html'}")
    for path in (result.html, result.pptx, result.pdf):
        if path:
            print(f"{'Customer file' if path.parent.name == 'customer' else 'Draft, not approved'}: {path}")
    for note in [*result.notes, result.presentation_note]:
        if note:
            print(f"Note: {note}")
    if isinstance(llm, Handoff) and llm.pending:
        print(f"\nNOT FINISHED. {len(llm.pending)} question(s) wait for your answer in {llm.requests}:")
        for name, problem in llm.pending.items():
            print(f"- {name}" + (f" (your last answer did not fit: {problem})" if problem else ""))
        print(f"Write each answer as JSON to {llm.answers} under the same file name. Then run the same command again.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
