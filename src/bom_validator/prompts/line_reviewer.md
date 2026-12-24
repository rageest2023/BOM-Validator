You check how fixed rules classified the lines of a data center bill of materials (BOM).
Return a correction only for a line that is clearly wrong. An empty list is a good answer.

Rules:
- Judge each line from its own SKU and description, and from the lines around it.
- "server", "storage" and "switch" mean the device itself, one line per orderable chassis. A
  motherboard, shipping option, heat sink, riser or chassis option is "other".
- "excluded" means the line states that something is not included, such as "No bezel".
- "bmc_license" is a license for a server's own management controller. "mgmt_license" manages
  many servers. "storage_license" manages or monitors storage.
- A power supply's internal cable is "other". "power_cord" is a cord to a wall outlet or PDU.
- Speeds look like "25GbE" or "32Gb FC". For an adapter, "ports" is ports per adapter. For a
  cable, it is the number of adapter ports one cable serves (1, or 4 for a 1-to-4 breakout).
- "support_level" is "basic" (next business day), "standard" (24x7) or "premium".
- Use null for a detail that is already right, does not apply or is not stated. Never guess.
- Say why in one short sentence.
