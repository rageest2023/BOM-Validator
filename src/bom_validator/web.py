"""The upload form. It runs on this computer only and keeps files in the output folder."""

from __future__ import annotations

import secrets
import tempfile
import threading
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from flask import Flask, abort, redirect, render_template, request, send_from_directory, url_for
from werkzeug.utils import secure_filename

from .config import Settings
from .llm import PROVIDERS, AgentError, connect
from .orchestrator import MAX_BOMS, MAX_SUPPORTING, NoReadableBom, Request, Upload, run

FILES = {  # the only files the app serves: name -> (folder, label)
    "report.html": ("internal", "Internal report"),
    "report.md": ("internal", "Internal report (Markdown)"),
    "DRAFT-visualization.html": ("internal", "Draft visualization, not approved by QA"),
    "visualization.html": ("customer", "Interactive visualization"),
    "customer-presentation.pptx": ("customer", "Customer presentation (PowerPoint)"),
    "customer-presentation.pdf": ("customer", "Customer presentation (PDF)"),
}


def create_app(settings: Settings, output: Path) -> Flask:
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024
    output = output.resolve()
    runs: dict[str, dict] = {}

    @app.before_request
    def local_only():
        # Stops another website from reaching this app through the user's browser.
        if request.host.split(":")[0] not in ("127.0.0.1", "localhost"):
            abort(403)
        origin = request.headers.get("Origin")
        if request.method == "POST" and origin and origin != request.host_url.rstrip("/"):
            abort(403)

    def page(error: str = "") -> str:
        return render_template("form.html", term=settings.requirements_term, boms=MAX_BOMS, supporting=MAX_SUPPORTING,
                               error=error, providers=PROVIDERS, settings=settings)

    @app.get("/")
    def form():
        return page()

    @app.post("/runs")
    def start():
        uploads = Path(tempfile.mkdtemp(prefix="bom-validator-"))

        def save(name: str) -> Upload | None:
            f = request.files.get(name)
            if not f or not f.filename:
                return None
            path = uploads / f"{name}-{secure_filename(f.filename) or 'file'}"
            f.save(path)
            return Upload(path, Path(f.filename.replace("\\", "/")).name)

        yes = lambda name: request.form.get(name) == "yes"  # noqa: E731
        boms = [u for n in range(1, MAX_BOMS + 1) if (u := save(f"bom{n}"))]
        region = request.form.get("region", "").strip()
        needs = save("requirements") if yes("compare") else None
        error = ("Choose at least one BOM file." if not boms else "Enter the deployment country or region." if not region
                 else f"Choose the {settings.requirements_term} file, or turn the comparison off." if yes("compare") and not needs else "")
        if error:
            _delete(uploads)
            return page(error), 400
        job = Request(
            boms=boms, region=region, context=request.form.get("context", "").strip(), requirements=needs, compare=yes("compare"),
            visualize=yes("visualize"), present=yes("visualize") and yes("present"),
            supporting=[u for n in range(1, MAX_SUPPORTING + 1) if (u := save(f"supporting{n}"))], allow_marked=yes("allow_marked"),
        )
        key = f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
        state = runs[key] = {"step": "Starting", "done": False, "error": "", "result": None}
        offline = not yes("use_llm")
        text = lambda name: request.form.get(name, "").strip()  # noqa: E731
        chosen = replace(settings, provider=text("provider") or settings.provider, model=text("model"), base_url=text("base_url"),
                         effort=settings.effort if text("provider") in ("", settings.provider) else "")
        api_key = text("api_key")  # used for this run only: it is not saved, logged or shown again

        def work():
            try:
                llm = None if offline else connect(chosen, api_key)
                state["result"] = run(job, settings, output / key, llm, lambda step: state.update(step=step))
            except (AgentError, NoReadableBom, ValueError) as exc:
                state["error"] = str(exc)
            except Exception as exc:
                app.logger.exception("Run failed")
                state["error"] = f"The run stopped on an unexpected error ({type(exc).__name__}). See the terminal for details."
            finally:
                _delete(uploads)
                state["done"] = True

        threading.Thread(target=work, daemon=True).start()
        return redirect(url_for("status", key=key))

    @app.get("/runs/<key>")
    def status(key: str):
        state = runs.get(key) or abort(404)
        found = [(name, folder, label) for name, (folder, label) in FILES.items() if (output / key / folder / name).is_file()]
        return render_template("status.html", key=key, state=state, files=found if state["done"] else [])

    @app.get("/runs/<key>/<name>")
    def file(key: str, name: str):
        if key not in runs or name not in FILES:
            abort(404)
        return send_from_directory(output / key / FILES[name][0], name, as_attachment=not name.endswith((".html", ".pdf")))

    return app


def _delete(folder: Path) -> None:
    for path in folder.iterdir():
        path.unlink()
    folder.rmdir()
