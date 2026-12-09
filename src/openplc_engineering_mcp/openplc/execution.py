"""OpenPLC execution configuration inspection."""

from typing import Literal, TypedDict, cast

from openplc_engineering_mcp.openplc.native_configuration import inspect_resource

TaskTrigger = Literal["Cyclic", "Interrupt"]


class ExecutionTask(TypedDict):
    name: str
    triggering: TaskTrigger
    interval: str | None
    priority: int


class ProgramInstance(TypedDict):
    name: str
    task: str
    program: str


class ExecutionConfiguration(TypedDict):
    tasks: list[ExecutionTask]
    program_instances: list[ProgramInstance]


def get_execution_configuration(project_path: str) -> ExecutionConfiguration:
    """Project native Task and Program Instance models into the existing MCP contract."""
    return cast(ExecutionConfiguration, inspect_resource(project_path, "execution"))
