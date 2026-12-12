"""Port validation (web app LAWBOT_PORT and LAWBOT_MODEL_SERVER, model server LAWBOT_MODEL_SERVER_PORT)."""


def parse_port(name, value):
    """Return an integer in 1024-65535; otherwise raise ValueError naming the variable."""
    try:
        port = int(value.strip())
    except ValueError:
        raise ValueError(f'{name}는 1024–65535 정수: {value!r}') from None
    if not 1024 <= port <= 65535:
        raise ValueError(f'{name}는 1024–65535 정수: {port}')
    return port
