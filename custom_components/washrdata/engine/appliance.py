"""Program names reported by the appliance itself, e.g. through its app integration.

Such integrations report a program as a key ("dishcare_dishwasher_program_eco_50"
from Home Connect). The run is labelled with a readable name ("Eco 50"); a
program renamed by the user keeps receiving runs, through an alias of the key.
"""

from __future__ import annotations

# States that carry no program.
NO_PROGRAM_STATES = frozenset({"", "unknown", "unavailable", "none", "null", "off"})


def valid_program(raw: str | None) -> bool:
    return raw is not None and raw.strip().lower() not in NO_PROGRAM_STATES


def program_name(raw: str) -> str:
    """A readable name: "dishcare_dishwasher_program_eco_50" -> "Eco 50".

    Keys in dotted form ("Dishcare.Dishwasher.Program.Eco50") keep their last
    part; names that already read as text are kept as they are.
    """
    name = raw.strip()
    if " " in name:
        return name
    if "." in name:
        name = name.rsplit(".", 1)[-1]
    marker = name.lower().rfind("program_")
    if marker >= 0 and marker + len("program_") < len(name):
        name = name[marker + len("program_") :]
    name = name.replace("_", " ").strip()
    return name[:1].upper() + name[1:] if name else raw.strip()
