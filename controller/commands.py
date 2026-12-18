import re

QUINT_FLAGS = {
    "--main": ("all", r"[A-Za-z_][A-Za-z0-9_]*"),
    "--invariant": ("run,verify", r"[A-Za-z_][A-Za-z0-9_]*"),
    "--init": ("run,verify", r"[A-Za-z_][A-Za-z0-9_]*"),
    "--step": ("run,verify", r"[A-Za-z_][A-Za-z0-9_]*"),
    "--max-steps": ("run", r"[0-9]{1,4}"),
    "--max-samples": ("run,test", r"[0-9]{1,6}"),
    "--verbosity": ("all", r"[0-5]"),
    "--backend": ("verify", r"tlc"),
    "--match": ("test", r"[A-Za-z_][A-Za-z0-9_]*"),
    "--temporal": ("verify", r"[A-Za-z_][A-Za-z0-9_]*"),
}


def validate_custom_args(verifier, args, mode="typecheck"):
    if not isinstance(args, list) or len(args) > 12:
        raise ValueError("Custom arguments must be a list of at most 12 flags")
    if verifier not in ("tlaps", "quint", "apalache", "tlc") and args:
        raise ValueError("Custom arguments are not supported for this verifier")
    if verifier == "tlc":
        allowed = {
            "-workers": r"(?:[1-9]|[1-5][0-9]|6[0-4])",
            "-coverage": r"[1-9][0-9]{0,2}",
            "-seed": r"[0-9]{1,18}",
            "-depth": r"[1-9][0-9]{0,4}",
        }
        single = {"-simulate", "-difftrace"}
        for arg in args:
            if not isinstance(arg, str) or len(arg) > 120:
                raise ValueError("Invalid TLC argument")
            flag, sep, value = arg.partition("=")
            if not (
                (not sep and flag in single)
                or (sep and flag in allowed and re.fullmatch(allowed[flag], value))
            ):
                raise ValueError("Unsupported TLC argument: " + str(arg)[:90])
        if any(arg.startswith("-depth=") for arg in args) and "-simulate" not in args:
            raise ValueError("TLC -depth requires -simulate")
        if len({arg.split("=", 1)[0] for arg in args}) != len(args):
            raise ValueError("Duplicate TLC arguments")
        return args
    if verifier == "apalache":
        allowed = {
            "--no-deadlock": r"true|false",
            "--timeout-smt": r"[0-9]{1,5}",
            "--algo": r"incremental|offline",
            "--smt-solver": r"z3|cvc5",
        }
        for arg in args:
            if not isinstance(arg, str) or len(arg) > 120:
                raise ValueError("Invalid custom argument")
            flag, sep, value = arg.partition("=")
            if not sep or flag not in allowed or not re.fullmatch(allowed[flag], value):
                raise ValueError("Unsupported Apalache argument: " + str(arg)[:90])
        return args
    if verifier == "tlaps":
        if args not in ([], ["-C"]):
            raise ValueError("TLAPS currently allows only -C")
        return args
    for arg in args:
        if not isinstance(arg, str) or len(arg) > 120 or "\x00" in arg:
            raise ValueError("Invalid custom argument")
        flag, separator, value = arg.partition("=")
        if not separator or flag not in QUINT_FLAGS:
            raise ValueError("Use supported --flag=value arguments")
        modes, pattern = QUINT_FLAGS[flag]
        if modes != "all" and mode not in modes.split(","):
            raise ValueError("Flag " + flag + " cannot be used with " + mode)
        if not re.fullmatch(pattern, value):
            raise ValueError("Invalid value for " + flag)
    return args


def flag_catalog():
    return {
        "apalache": {
            "url": "https://apalache-mc.org/docs/apalache/running.html",
            "flags": [
                {
                    "name": "--no-deadlock",
                    "example": "--no-deadlock=true",
                    "description": "Do not treat deadlock as a violation",
                    "modes": ["bounded", "simulate", "inductive"],
                },
                {
                    "name": "--timeout-smt",
                    "example": "--timeout-smt=30",
                    "description": "Per-SMT-query limit in seconds",
                    "modes": ["bounded", "simulate", "inductive"],
                },
                {
                    "name": "--algo",
                    "example": "--algo=incremental",
                    "description": "Search algorithm",
                    "modes": ["bounded", "simulate", "inductive"],
                },
                {
                    "name": "--smt-solver",
                    "example": "--smt-solver=z3",
                    "description": "Select SMT backend (cvc5 experimental)",
                    "modes": ["bounded", "simulate", "inductive"],
                },
            ],
        },
        "quint": {
            "url": "https://github.com/quint-co/quint/blob/main/docs/content/docs/quint.md",
            "flags": [
                {
                    "name": name,
                    "example": name
                    + "="
                    + (
                        "10"
                        if name == "--max-steps"
                        else (
                            "100"
                            if name == "--max-samples"
                            else (
                                "Safe"
                                if name in ("--invariant", "--temporal")
                                else (
                                    "Main"
                                    if name == "--main"
                                    else (
                                        "2"
                                        if name == "--verbosity"
                                        else (
                                            "init"
                                            if name == "--init"
                                            else (
                                                "step"
                                                if name == "--step"
                                                else (
                                                    "tlc"
                                                    if name == "--backend"
                                                    else "myTest"
                                                )
                                            )
                                        )
                                    )
                                )
                            )
                        )
                    ),
                    "description": "Allowed Quint argument",
                    "modes": (
                        ["parse", "typecheck", "test", "run", "verify"]
                        if modes == "all"
                        else modes.split(",")
                    ),
                }
                for name, (modes, pattern) in QUINT_FLAGS.items()
            ],
        },
        "tlaps": {
            "url": "https://github.com/tlaplus/tlapm",
            "flags": [
                {
                    "name": "-C",
                    "example": "-C",
                    "description": "Proof checking option",
                    "modes": ["proof"],
                }
            ],
        },
        "tlc": {
            "url": "https://github.com/tlaplus/tlaplus/blob/master/general/docs/current-tools.md",
            "flags": [
                {
                    "name": "-workers",
                    "example": "-workers=2",
                    "description": "Number of model-checker worker threads",
                    "modes": ["modelcheck"],
                },
                {
                    "name": "-coverage",
                    "example": "-coverage=1",
                    "description": "Print action coverage every N minutes",
                    "modes": ["modelcheck"],
                },
                {
                    "name": "-seed",
                    "example": "-seed=42",
                    "description": "Set the random generator seed",
                    "modes": ["modelcheck"],
                },
                {
                    "name": "-simulate",
                    "example": "-simulate",
                    "description": "Use random simulation instead of exhaustive model checking",
                    "modes": ["modelcheck"],
                },
                {
                    "name": "-depth",
                    "example": "-depth=20",
                    "description": "Maximum steps per random simulation",
                    "modes": ["modelcheck"],
                },
                {
                    "name": "-difftrace",
                    "example": "-difftrace",
                    "description": "Show only changes in counterexample states",
                    "modes": ["modelcheck"],
                },
            ],
        },
    }


def match_available_flags(name, raw):
    """Show only flags both permitted by policy and advertised by the installed CLI."""
    catalog = flag_catalog().get(name, {}).get("flags", [])
    if not isinstance(raw, dict):
        return []
    results = []
    for entry in catalog:
        found_modes = []
        for mode in entry.get("modes", []):
            cli_mode = (
                "check"
                if name == "apalache" and mode in ("bounded", "inductive")
                else mode
            )
            switches = raw.get(cli_mode, [])
            if isinstance(switches, list) and entry["name"] in switches:
                found_modes.append(mode)
        if found_modes:
            results.append({**entry, "modes": found_modes})
    return results
