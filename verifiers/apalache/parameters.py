import re

TOKEN = re.compile(r'\s*(\{|\}|,|"[A-Za-z0-9 ._-]{0,100}"|-?\d+|[A-Za-z][A-Za-z0-9_]*)')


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
