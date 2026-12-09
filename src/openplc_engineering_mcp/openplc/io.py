"""OpenPLC physical I/O configuration inspection."""

from typing import Literal, TypedDict, cast

from openplc_engineering_mcp.openplc.native_configuration import inspect_io

PinType = Literal["digitalInput", "digitalOutput", "analogInput", "analogOutput"]


class IOPoint(TypedDict):
    """A single physical I/O point of the active device board."""

    pin: str
    pin_type: PinType
    address: str
    alias: str | None


class IOConfiguration(TypedDict):
    """The selected device board and its active local physical I/O mapping."""

    device_board: str
    io_points: list[IOPoint]


def get_io_configuration(project_path: str) -> IOConfiguration:
    """Return stored native board and active local pin mappings; never live I/O."""
    return cast(IOConfiguration, inspect_io(project_path))
