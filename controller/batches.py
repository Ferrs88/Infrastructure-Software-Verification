import itertools
import re
from pathlib import PurePosixPath

MAX_RUNS = 100
MAX_PARAMETERS = 12
TOKEN = re.compile(r'\s*(\{|\}|,|"[A-Za-z0-9 ._-]{0,100}"|-?\d+|[A-Za-z][A-Za-z0-9_]*)')


def safe_path(value):
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise ValueError("Invalid source path")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or ".." in path.parts
        or not path.name
        or path.parts[0] == "."
    ):
        raise ValueError("Invalid source path")
    return str(path)


def parameter_literal(value):
    if type(value) is int and abs(value) <= 10000:
        return str(value)
    if (
        not isinstance(value, str)
        or len(value) > 2000
        or any(c in value for c in "\r\n\\\x00")
    ):
        raise ValueError(
            "Parameter values must be integers, quoted strings, or simple TLA+ sets"
        )

    tokens = []
    position = 0
    while position < len(value):
        match = TOKEN.match(value, position)
        if not match:
            raise ValueError("Invalid TLA+ parameter value")
        tokens.append(match.group(1))
        position = match.end()

    index = 0

    def parse():
        nonlocal index
        if index >= len(tokens):
            raise ValueError("Incomplete TLA+ parameter value")
        token = tokens[index]
        index += 1
        if token == "{":
            if index < len(tokens) and tokens[index] == "}":
                index += 1
                return
            while True:
                parse()
                if index >= len(tokens):
                    raise ValueError("Unclosed TLA+ set")
                separator = tokens[index]
                index += 1
                if separator == "}":
                    return
                if separator != ",":
                    raise ValueError("Invalid TLA+ set separator")
        elif token in ("}", ","):
            raise ValueError("Invalid TLA+ parameter value")

    parse()
    if index != len(tokens):
        raise ValueError("Unexpected content in TLA+ parameter value")
    return value.strip()


def validate_parameters(parameters):
    if not isinstance(parameters, dict) or len(parameters) > MAX_PARAMETERS:
        raise ValueError("Invalid parameter set")
    for name, value in parameters.items():
        if not isinstance(name, str) or not re.fullmatch(
            r"[A-Za-z][A-Za-z0-9_]*", name
        ):
            raise ValueError("Invalid parameter name")
        parameter_literal(value)
    return parameters


def expand_runs(verification, extension=".tla"):
    if not isinstance(verification, dict):
        raise ValueError("Invalid verification")

    cases = verification.get("cases")
    if cases is None:
        cases = [verification]
    if not isinstance(cases, list) or not 1 <= len(cases) <= MAX_RUNS:
        raise ValueError("Invalid verification cases")

    normalized = []
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("Invalid verification case")
        entrypoint = safe_path(case.get("entrypoint"))
        if not entrypoint.endswith(extension):
            raise ValueError("Expected a " + extension + " entrypoint")
        configs = case.get("configs")
        if configs is None:
            old = case.get("config")
            configs = [old] if old else [None]
        if not isinstance(configs, list) or not configs or len(configs) > MAX_RUNS:
            raise ValueError("Provide between 1 and 100 configs")
        configs = [safe_path(value) if value is not None else None for value in configs]
        if len(configs) != len(set(configs)):
            raise ValueError("Duplicate configurations")
        normalized.append(
            {
                "name": str(case.get("name", entrypoint))[:120],
                "entrypoint": entrypoint,
                "configs": configs,
            }
        )

    sets = verification.get("parameter_sets", [{}])
    if not isinstance(sets, list) or not 1 <= len(sets) <= MAX_RUNS:
        raise ValueError("parameter_sets must be a non-empty array")
    for values in sets:
        validate_parameters(values)

    sweeps = verification.get("sweeps", {})
    if not isinstance(sweeps, dict) or len(sweeps) > MAX_PARAMETERS:
        raise ValueError("Too many sweep parameters")

    keys = []
    sequences = []
    for name, spec in sweeps.items():
        if not isinstance(name, str) or not re.fullmatch(
            r"[A-Za-z][A-Za-z0-9_]*", name
        ):
            raise ValueError("Invalid sweep parameter name")
        if isinstance(spec, list):
            sequence = spec
        elif isinstance(spec, dict):
            if "values" in spec:
                sequence = spec["values"]
            else:
                start = spec.get("start")
                stop = spec.get("stop")
                step = spec.get("step", 1)
                if any(
                    type(n) is not int or abs(n) > 10000 for n in (start, stop, step)
                ):
                    raise ValueError("Sweeps must use bounded integers")
                if step <= 0 or stop < start:
                    raise ValueError("Invalid sweep range")
                sequence = list(range(start, stop + 1, step))
        else:
            raise ValueError("Invalid sweep")
        if not isinstance(sequence, list) or not 1 <= len(sequence) <= MAX_RUNS:
            raise ValueError("Invalid sweep values")
        for value in sequence:
            parameter_literal(value)
        keys.append(name)
        sequences.append(sequence)

    for values in sets:
        overlapping = set(values) & set(keys)
        if overlapping:
            raise ValueError(
                "Parameter defined in both parameter_sets and sweeps: "
                + sorted(overlapping)[0]
            )
        if len(values) + len(keys) > MAX_PARAMETERS:
            raise ValueError("Too many parameters per run")

    fault_cases = verification.get(
        "fault_scenarios", [{"name": "Default", "parameters": {}}]
    )
    if not isinstance(fault_cases, list) or not 1 <= len(fault_cases) <= 20:
        raise ValueError("fault_scenarios must contain 1-20 named scenarios")
    scenario_names = set()
    for scenario in fault_cases:
        if (
            not isinstance(scenario, dict)
            or not isinstance(scenario.get("name"), str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,79}", scenario["name"])
        ):
            raise ValueError("Fault scenarios need a short safe name")
        if scenario["name"] in scenario_names:
            raise ValueError("Duplicate fault scenario")
        scenario_names.add(scenario["name"])
        validate_parameters(scenario.get("parameters", {}))
        for values in sets:
            if set(scenario.get("parameters", {})) & (set(values) | set(keys)):
                raise ValueError(
                    "Fault scenario parameters overlap with sweeps or exact combinations"
                )
            if (
                len(scenario.get("parameters", {})) + len(values) + len(keys)
                > MAX_PARAMETERS
            ):
                raise ValueError("Too many parameters in fault scenario")

    total = (
        sum(len(case["configs"]) for case in normalized) * len(sets) * len(fault_cases)
    )
    for sequence in sequences:
        total *= len(sequence)
        if total > MAX_RUNS:
            raise ValueError("Too many runs; maximum is 100")
    if total > MAX_RUNS:
        raise ValueError("Too many runs; maximum is 100")

    combinations = itertools.product(*sequences) if sequences else [()]
    options = [dict(zip(keys, combination)) for combination in combinations]
    result = []
    for case in normalized:
        for config in case["configs"]:
            for parameter_set in sets:
                for sweep_values in options:
                    for scenario in fault_cases:
                        parameters = {
                            **parameter_set,
                            **sweep_values,
                            **scenario.get("parameters", {}),
                        }
                        case_name = (
                            case["name"]
                            if len(fault_cases) == 1 and scenario["name"] == "Default"
                            else case["name"] + " / " + scenario["name"]
                        )
                        result.append(
                            {
                                "case_name": case_name,
                                "entrypoint": case["entrypoint"],
                                "config": config,
                                "parameters": parameters,
                            }
                        )
    return result
