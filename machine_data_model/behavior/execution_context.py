"""Execution context and template variable resolution.

This module defines the ExecutionContext class for managing control flow
execution state and provides utilities for resolving template variables in
strings and values.
"""

from enum import IntEnum
import re
from typing import Any

from machine_data_model.behavior.execution_error import ExecutionError
from machine_data_model.nodes.subscription.variable_subscription import (
    SubscriptionCallback,
)

template_re = re.compile(r"\$\{([^}]+)\}")


def is_template_variable(string: str) -> bool:
    """Check if the string is a template variable.

    Template variables are defined as `${variable_name}`.

    Args:
        string (str):
            The string to check.

    Returns:
        bool:
            True if the string is a template variable, False otherwise.

    """
    return bool(template_re.fullmatch(string))


def contains_template_variables(string: str) -> bool:
    """Check if the string contains any template variable.

    Template variables are defined as `${variable_name}`.

    Args:
        string (str):
            The string to check.

    Returns:
        bool:
            True if the string contains at least one template variable, False
            otherwise.

    """
    return bool(template_re.search(string))


def resolve_string_in_context(string: str, context: "ExecutionContext") -> Any:
    """Resolve all template variables in the string using the provided context.

    A template variable is defined as `${variable_name}` and will be replaced by
    the value of `variable_name` in the context.

    Args:
        string (str):
            The string containing template variables to resolve.
        context (ExecutionContext):
            The context to use for resolving template variables.

    Returns:
        Any:
            The string with all template variables resolved. If the entire
            string is a single template variable, the value of that variable is
            returned directly.

    """
    if not contains_template_variables(string):
        return string

    if is_template_variable(string):
        match = template_re.fullmatch(string)
        assert match is not None
        return context.get_value(match.group(1))

    matches = list(template_re.finditer(string))
    for match in reversed(matches):
        variable_name = match.group(1)
        span = match.span()

        # substitute the variable with its value in the context
        variable_value = str(context.get_value(variable_name))
        string = string[: span[0]] + variable_value + string[span[1] :]

    return string


def check_store_as(store_as: Any) -> dict[str, str]:
    """Check the `store_as` of a call node.

    Args:
        store_as (Any):
            The value given to the node: `None`, or a mapping from the name of a
            return value of the method to the name it is stored under in the
            context.

    Returns:
        dict[str, str]:
            The mapping, empty when `store_as` is `None`.

    Raises:
        ValueError:
            If `store_as` is not a mapping of non-empty strings.

    """
    if store_as is None:
        return {}
    if not isinstance(store_as, dict) or not all(
        isinstance(k, str) and isinstance(v, str) and k and v
        for k, v in store_as.items()
    ):
        raise ValueError(
            "store_as of a call must map return names to context names, "
            f"got {store_as!r}"
        )
    return dict(store_as)


def resolve_value(value: Any, context: "ExecutionContext") -> Any:
    """Resolve the value of a variable in the context.

    If the value is a string containing template variables, it is resolved using
    the context. Otherwise, the value is returned as is.

    Args:
        value (Any):
            The value to resolve.
        context (ExecutionContext):
            The context to use for resolving template variables.

    Returns:
        Any:
            The resolved value.

    """
    if isinstance(value, str) and contains_template_variables(value):
        return resolve_string_in_context(value, context)
    return value


class ControlFlowStatus(IntEnum):
    """Enumeration representing the status of a control flow graph execution.

    Attributes:
        READY (0):
            The control flow graph is ready to be executed.
        RUNNING (1):
            The control flow graph is currently being executed.
        WAITING_FOR_EVENT (2):
            The control flow graph is waiting for a local event to occur.
        WAITING_FOR_RESPONSE (3):
            The control flow graph is waiting for a response of the remote
            execution identified by the current program counter.
        RESPONSE_RECEIVED (4):
            The control flow graph has received the response from the remote
            execution and can continue execution.
        COMPLETED (5):
            The control flow graph has completed execution.
        FAILED (6):
            The control flow graph has failed during execution.

    """

    READY = 0
    RUNNING = 1
    WAITING_FOR_EVENT = 2
    WAITING_FOR_RESPONSE = 3
    RESPONSE_RECEIVED = 4
    COMPLETED = 5
    FAILED = 6


class ExecutionContext:
    """Execution context for a control flow graph.

    It contains the local variables and the program counter of the control flow
    graph execution.

    Attributes:
        _context_id (str):
            The unique identifier of the context.
        _locals (dict[str, Any]):
            The local variables of the context.
        _node_state (dict[int, dict[str, Any]]):
            The internal state of the control flow nodes, by program counter.
            It is separate from the local variables, whose names are chosen by
            the user.
        _pc (int):
            The program counter of the context.
        _status (ControlFlowStatus):
            The status of the control flow graph execution.
        active_request (str | None):
            The correlation id of the active request, if any.

    """

    _context_id: str
    _locals: dict[str, Any]
    _node_state: dict[int, dict[str, Any]]
    _pc: int
    _status: ControlFlowStatus
    active_request: str | None
    _subscription_callback: SubscriptionCallback | None
    _error: ExecutionError | None

    def __init__(self, context_id: str, **kwargs: dict[str, Any]):
        """Initialize a new ExecutionContext instance.

        Args:
            context_id (str):
                The unique identifier of the context.
            **kwargs (dict[str, Any]):
                The local variables of the context.

        """
        self._context_id = context_id
        self._locals: dict[str, Any] = {}  # local variables
        self._node_state = {}
        self._pc = 0  # program counter
        self._status = ControlFlowStatus.READY
        self.active_request: str | None = None
        self._subscription_callback = None
        self._error = None
        self.set_all_values(**kwargs)

    def set_all_values(self, **kwargs: dict[str, Any]) -> None:
        """Set the values of the local variables in the context.

        Args:
            **kwargs (dict[str, Any]):
                The local variables to set in the context.

        """
        if not self.is_active():
            raise ValueError("Attempt to set values on an inactive context")

        for key, value in kwargs.items():
            key = resolve_string_in_context(key, self)
            self._locals[key] = value

    def has_value(self, var_name: str) -> bool:
        """Check if a local variable exists in the context.

        Args:
            var_name (str):
                The name of the local variable.

        Returns:
            bool:
                True if the local variable exists, False otherwise.

        """
        var_name = resolve_string_in_context(var_name, self)
        return var_name in self._locals

    def get_value(self, var_name: str) -> Any:
        """Get the value of a local variable in the context.

        Args:
            var_name (str):
                The name of the local variable.

        Returns:
            Any:
                The value of the local variable.

        Raises:
            KeyError:
                If the local variable does not exist in the context.

        """
        var_name = resolve_string_in_context(var_name, self)
        if var_name not in self._locals:
            raise KeyError(
                f"Variable '{var_name}' not found in context {self.locals()}"
            )
        return self._locals[var_name]

    def set_value(self, var_name: str, value: Any) -> None:
        """Set the value of a local variable in the context.

        Args:
            var_name (str):
                The name of the local variable.
            value (Any):
                The value of the local variable.

        """
        self.set_all_values(**{var_name: value})

    def delete_value(self, var_name: str) -> None:
        """Delete a local variable from the context.

        Args:
            var_name (str):
                The name of the local variable.

        """
        var_name = resolve_string_in_context(var_name, self)
        if var_name in self._locals:
            del self._locals[var_name]

    def get_node_state(self, key: str) -> Any:
        """Get a value of the internal state of the current node.

        Args:
            key (str):
                The name of the value.

        Returns:
            Any:
                The value, or None if it is not set.

        """
        return self._node_state.get(self._pc, {}).get(key)

    def set_node_state(self, key: str, value: Any) -> None:
        """Set a value of the internal state of the current node.

        Args:
            key (str):
                The name of the value.
            value (Any):
                The value.

        Raises:
            ValueError:
                If the context is not active.

        """
        if not self.is_active():
            raise ValueError("Attempt to set node state on an inactive context")
        self._node_state.setdefault(self._pc, {})[key] = value

    def pop_node_state(self, key: str) -> Any:
        """Remove a value from the internal state of the current node.

        Args:
            key (str):
                The name of the value.

        Returns:
            Any:
                The removed value, or None if it was not set.

        """
        return self._node_state.get(self._pc, {}).pop(key, None)

    def set_subscription_callback(
        self,
        callback: SubscriptionCallback | None,
    ) -> None:
        """Set the callback used by scoped subscriptions in this context.

        Args:
            callback (SubscriptionCallback | None):
                The callback to attach to subscriptions created during this
                execution context. Set to None to clear the scoped callback.

        """
        self._subscription_callback = callback

    def get_subscription_callback(
        self,
    ) -> SubscriptionCallback | None:
        """Get the callback used by scoped subscriptions in this context.

        Returns:
            SubscriptionCallback | None:
                The callback attached to subscriptions created during this
                execution context, if any.

        """
        return self._subscription_callback

    def get_pc(self) -> int:
        """Get the program counter of the context.

        Returns:
            int:
                The program counter of the context.

        """
        return self._pc

    def set_pc(self, pc: int) -> None:
        """Set the program counter of the context.

        Args:
            pc (int):
                The new program counter of the context.

        """
        self._pc = pc

    def deactivate(self) -> None:
        """Complete the context.

        Does nothing if the context is already terminal, so that a failed
        context is never turned into a completed one.
        """
        if self.is_active():
            self._status = ControlFlowStatus.COMPLETED

    def fail(self, error: ExecutionError) -> None:
        """Terminate an active context in error.

        The context becomes inactive with status `FAILED`, the error is stored
        and the pending request, if any, is cleared. Terminal states are final:
        a completed or failed context cannot be failed (see `reject_completion`
        for the completion check).

        Args:
            error (ExecutionError):
                The reason of the failure.

        Raises:
            ValueError:
                If the context is already terminal.

        """
        if not self.is_active():
            raise ValueError(
                f"cannot fail context {self._context_id}: it is already "
                f"{self._status.name}"
            )
        self._set_failed(error)

    def reject_completion(self, error: ExecutionError) -> None:
        """Turn a just-completed context into a failed one.

        Used by the completion check of a composite method (for example a
        return value that the control flow never set), which can only be done
        after the graph ran to its end. Only a `COMPLETED` context is accepted.

        Args:
            error (ExecutionError):
                The reason of the failure.

        Raises:
            ValueError:
                If the context is not `COMPLETED`.

        """
        if self._status is not ControlFlowStatus.COMPLETED:
            raise ValueError(
                f"cannot reject the completion of context {self._context_id}: "
                f"it is {self._status.name}"
            )
        self._set_failed(error)

    def _set_failed(self, error: ExecutionError) -> None:
        """Set the failed state."""
        self._status = ControlFlowStatus.FAILED
        self._error = error
        self.active_request = None

    @property
    def error(self) -> ExecutionError | None:
        """Get the error that terminated the context, if any.

        Returns:
            ExecutionError | None:
                The error set by `fail`, or None if the context did not fail.

        """
        return self._error

    def is_active(self) -> bool:
        """Check if the context is active.

        Returns:
            bool:
                True if the context is active, False otherwise.

        """
        return self._status not in [
            ControlFlowStatus.COMPLETED,
            ControlFlowStatus.FAILED,
        ]

    @property
    def status(self) -> ControlFlowStatus:
        """Get the status of the control flow graph execution.

        Returns:
            ControlFlowStatus:
                The status of the control flow graph execution.

        """
        return self._status

    @status.setter
    def status(self, status: ControlFlowStatus) -> None:
        """Set the status of the control flow graph execution.

        Args:
            status (ControlFlowStatus):
                The new status of the control flow graph execution.

        """
        self._status = status

    def locals(self) -> dict[str, Any]:
        """Get the local variables of the context.

        Returns:
            dict[str, Any]:
                The local variables of the context.

        """
        return self._locals

    def id(self) -> str:
        """Get the unique identifier of the context.

        Returns:
            str:
                The unique identifier of the context.

        """
        return self._context_id

    def __str__(self) -> str:
        """Return a string representation of the ExecutionContext.

        Returns:
            str:
                A string representation of the ExecutionContext.

        """
        return (
            f"ExecutionContext(id={self._context_id}, "
            f"pc={self._pc}, "
            f"status={self._status})"
        )
