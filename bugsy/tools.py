"""Explicit, synthetic Bugsy tools for native AmphionLive calls."""

STATUS = {"connected": True, "battery_percent": 85, "recording": False}
RECORDING = {
    "recording_id": "REC-001",
    "recorded_at": "2026-12-14T10:30:00+11:00",
    "duration_seconds": 30,
    "upload_status": "uploaded",
}
SCREENS = ["home", "recordings", "device", "help"]
HELP = {
    "connect": "Enable Bluetooth, open the Device screen, then select Connect device.",
    "record": "Use the Recordings screen to check recent recordings and their upload status.",
    "battery": "Open the Device screen to check the battery level.",
}


def schema(name, description, properties=None):
    fields = properties or {}
    return {
        "type": "function",
        "function": {
            "name": name, "description": description,
            "parameters": {"type": "object", "properties": fields, "required": list(fields),
                           "additionalProperties": False},
        },
    }


SCHEMAS = [
    schema("get_device_status", "Get the synthetic device connection, battery and recording status."),
    schema("get_latest_recording", "Find the most recent synthetic device recording and its upload status."),
    schema("navigate_to_screen", "Record a simulated Bugsy navigation action.",
           {"screen": {"type": "string", "enum": SCREENS}}),
    schema("search_device_help", "Find device help in the synthetic support catalogue.",
           {"query": {"type": "string", "minLength": 1, "maxLength": 300}}),
]
PARAMETERS = {item["function"]["name"]: item["function"]["parameters"]["properties"] for item in SCHEMAS}


def validate(name, arguments):
    fields = PARAMETERS.get(name) if isinstance(name, str) else None
    if fields is None:
        raise ValueError("Unregistered tool")
    if not isinstance(arguments, dict) or arguments.keys() != fields.keys():
        raise ValueError("Unexpected or missing tool arguments")
    for key, value in arguments.items():
        limits = fields[key]
        if not isinstance(value, str) or not value.strip() or len(value) > limits.get("maxLength", 300):
            raise ValueError(f"Invalid {key} argument")
        if "enum" in limits and value not in limits["enum"]:
            raise ValueError(f"Unsupported {key}")
    return arguments


def execute(name, arguments):
    args = validate(name, arguments)
    if name == "get_device_status":
        return dict(STATUS)
    if name == "get_latest_recording":
        return dict(RECORDING)
    if name == "navigate_to_screen":
        return {"screen": args["screen"], "simulated": True}
    query = args["query"].casefold()
    return {"matches": [answer for topic, answer in HELP.items() if topic in query]}
