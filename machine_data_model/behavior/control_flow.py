"""Control flow graph implementation.

This module defines the ControlFlow class which represents a control flow graph
implementing the logic of a run-time method.
"""

from collections.abc import Sequence
import logging
from typing import TYPE_CHECKING

from machine_data_model.behavior.control_flow_node import (
    ControlFlowNode,
    ExecutionNodeResult,
    execution_error,
)
from machine_data_model.behavior.execution_context import ExecutionContext
from machine_data_model.behavior.execution_error import (
    ExecutionError,
    ExecutionErrorCode,
    sanitize_detail,
)
from machine_data_model.protocols.frost_v1.frost_message import FrostMessage
from machine_data_model.tracing import (
    trace_control_flow_end,
    trace_control_flow_start,
)

if TYPE_CHECKING:
    from machine_data_model.nodes.composite_method import (
        composite_method_node,
    )

    CompositeMethodNode = composite_method_node.CompositeMethodNode

_logger = logging.getLogger(__name__)

# Longest exception text kept in the error of a node that raised, in characters.
_MAX_EXCEPTION_TEXT = 256


def _size(nodes: Sequence[ControlFlowNode]) -> int:
    """Count the nodes of a block, those inside the branches included."""
    return sum(
        1 + sum(_size(branch) for branch in node.branches() or ())
        for node in nodes
    )


class ControlFlow:
    """Control flow graph for specifying dynamic behavior inside the data model.

    It consists of a list of control flow nodes that are executed in sequence.
    Different execution flows are not supported in this version of the control
    flow graph.

    Attributes:
        _nodes (Sequence[ControlFlowNode]):
            A list of control flow nodes in the control flow graph.
        _composite_method_node ("CompositeMethodNode | None"):
            The composite method node that owns this control flow graph.

    """

    _nodes: list[ControlFlowNode]
    _composite_method_node: "CompositeMethodNode | None"

    # Default of the `strict` argument. Production code keeps False; the test
    # suite sets it to True so that an unexpected exception shows its
    # traceback instead of becoming an error result.
    default_strict: bool = False

    def __init__(
        self,
        nodes: Sequence[ControlFlowNode] | None = None,
        composite_method_node: "CompositeMethodNode | None" = None,
        strict: bool | None = None,
    ):
        """Initialize a new ControlFlow instance.

        Args:
            nodes (Sequence[ControlFlowNode] | None):
                A list of control flow nodes in the control flow graph.
            composite_method_node ("CompositeMethodNode | None"):
                The composite method node that owns this control flow graph.
            strict (bool | None):
                If True, an unexpected exception raised by a node is re-raised
                instead of being turned into a failure. Meant for development
                and tests, where the traceback is more useful than an error
                result. If None, `ControlFlow.default_strict` is used.

        """
        self._blocks = nodes if nodes is not None else []
        self._nodes: list[ControlFlowNode] = []
        # For each node, the position that follows it: if it completes, and if
        # it is a decision that chose its second branch.
        self._next: list[tuple[int, int]] = []
        self._link(self._blocks, _size(self._blocks))
        self._composite_method_node = composite_method_node
        self._strict = strict

        # Set parent CFG reference on all nodes
        for node in self._nodes:
            if node._parent_cfg is None:
                node._parent_cfg = self

    def _link(self, nodes: Sequence[ControlFlowNode], after: int) -> None:
        """Lay out a block of nodes and compute what follows each of them.

        A decision is followed by its first branch, then by the second one.
        Every successor is further ahead, so an execution always ends.

        Args:
            nodes (Sequence[ControlFlowNode]):
                The nodes of the block, in order.
            after (int):
                The position to continue from at the end of the block.

        """
        for index, node in enumerate(nodes):
            pc = len(self._nodes)
            is_last = index == len(nodes) - 1
            follow = after if is_last else pc + _size([node])
            self._nodes.append(node)
            branches = node.branches()
            if branches is None:
                self._next.append((follow, follow))
                continue
            first, second = branches
            self._next.append(
                (pc + 1, pc + 1 + _size(first) if second else follow)
            )
            self._link(first, follow)
            self._link(second, follow)

    @property
    def strict(self) -> bool:
        """Whether unexpected exceptions are re-raised (resolved lazily).

        If no value was given at construction, `ControlFlow.default_strict` is
        read each time, so graphs built before the default changed (for
        example at import time) follow it.

        Returns:
            bool:
                True if an unexpected exception is re-raised.

        """
        if self._strict is None:
            return ControlFlow.default_strict
        return self._strict

    @strict.setter
    def strict(self, value: bool | None) -> None:
        """Set the strict mode, or None to follow the default."""
        self._strict = value

    def nodes(self) -> Sequence[ControlFlowNode]:
        """Get every control flow node, those inside the branches included.

        The program counter is a position in this list. In a graph without
        decisions it is the list given at construction.

        Returns:
            Sequence[ControlFlowNode]:
                The list of control flow nodes in the control flow graph.

        """
        return self._nodes

    def blocks(self) -> Sequence[ControlFlowNode]:
        """Get the top level nodes, the structure the graph was built from.

        Returns:
            Sequence[ControlFlowNode]:
                The nodes that are not inside a branch.

        """
        return self._blocks

    @property
    def composite_method_node(self) -> "CompositeMethodNode | None":
        """Get the composite method node that owns this control flow graph.

        Returns:
            "CompositeMethodNode | None":
                The composite method node, or None if not set.

        """
        return self._composite_method_node

    def get_data_model_id(self) -> str:
        """Get the data model ID associated with this control flow graph.

        Returns:
            str:
                The data model ID, or empty string if not available.

        """
        if (
            self._composite_method_node
            and self._composite_method_node.data_model
        ):
            return self._composite_method_node.data_model.name
        return ""

    def get_composite_method_id(self) -> str:
        """Get the ID of the composite method that owns the control flow graph.

        Returns:
            str:
                The composite method node ID, or empty string if not available.

        """
        if self._composite_method_node:
            return self._composite_method_node.id
        return ""

    def get_current_node(
        self, context: ExecutionContext
    ) -> ControlFlowNode | None:
        """Get the control flow node pointed by the program counter.

        Args:
            context (ExecutionContext):
                The execution context of the control flow graph.

        Returns:
            ControlFlowNode | None:
                The current control flow node, or None if the program counter is
                out of bounds.

        """
        # If the cfg is terminated return None
        if not context.is_active():
            return None

        return self._nodes[context.get_pc()]

    def _execute_node(
        self, node: ControlFlowNode, context: ExecutionContext
    ) -> ExecutionNodeResult:
        """Execute a node, turning an unexpected exception into a failure.

        Only `Exception` is converted: `KeyboardInterrupt`, `SystemExit` and
        `asyncio.CancelledError` keep propagating.

        Args:
            node (ControlFlowNode):
                The node to execute.
            context (ExecutionContext):
                The execution context of the control flow graph.

        Returns:
            ExecutionNodeResult:
                The result of the node, or a `FAILURE` with code
                `UNEXPECTED_ERROR` if the node raised.

        """
        try:
            return node.execute(context)
        except Exception as exc:
            if self.strict:
                raise
            node_name = node.node or type(node).__name__
            _logger.error(
                "Unexpected error in node '%s' (context %s)",
                node_name,
                context.id(),
                exc_info=True,
            )
            released: list[FrostMessage] = []
            try:
                released = list(node.release(context) or [])
            except Exception:
                _logger.error(
                    "Failed to release node '%s' (context %s)",
                    node_name,
                    context.id(),
                    exc_info=True,
                )
            return execution_error(
                ExecutionError(
                    ExecutionErrorCode.UNEXPECTED_ERROR,
                    # The text of an exception can carry data of a peer (a
                    # keyword name, a path): keep it on one line and bounded.
                    f"{type(exc).__name__}: "
                    f"{sanitize_detail(str(exc), _MAX_EXCEPTION_TEXT)}",
                    node=node_name,
                ),
                released,
            )

    def execute(self, context: ExecutionContext) -> list[FrostMessage]:
        """Execute the control flow graph with the specified execution context.

        The context is deactivated when the control flow graph reaches the end
        of the graph.

        Args:
            context (ExecutionContext):
                The execution context of the control flow graph.

        Returns:
            list[FrostMessage]:
                A list of Frost messages to be sent as a result of executing the
                control flow graph.

        """
        # A terminal context (completed or failed) is never executed again.
        if not context.is_active():
            return []

        data_model_id = self.get_data_model_id()

        # Trace control flow start.
        trace_control_flow_start(
            control_flow_id=context.id(),
            total_steps=len(self._nodes),
            source=context.id(),
            data_model_id=data_model_id,
        )

        messages: list[FrostMessage] = []
        pc = context.get_pc()
        executed_steps = 0

        while pc < len(self._nodes):
            node = self._nodes[pc]
            # TODO: fix me here if contains_template_variables(node.node):
            # node.node = context.get_value(node.node)

            result = self._execute_node(node, context)
            executed_steps += 1

            if result.messages:
                messages.extend(result.messages)
            if not context.is_active():
                # A re-entrant resume (for example a notification triggered by
                # the node itself) already completed or failed this context
                # while the node was running: that outcome is final, and its
                # execution already traced the end of the graph.
                return messages
            if result.failed:
                assert result.error is not None
                # The node already released what it owns (subscriptions and
                # context keys) before returning the failure.
                context.fail(result.error)
            if not result.success:
                # Trace control flow end (failure or not done yet)
                trace_control_flow_end(
                    control_flow_id=context.id(),
                    success=False,
                    executed_steps=executed_steps,
                    final_pc=pc,
                    source=context.id(),
                    data_model_id=data_model_id,
                )
                return messages
            pc = self._next[pc][result.take_else]
            context.set_pc(pc)

        context.deactivate()

        # Trace control flow end (success)
        trace_control_flow_end(
            control_flow_id=context.id(),
            success=True,
            executed_steps=executed_steps,
            final_pc=pc,
            source=context.id(),
            data_model_id=data_model_id,
        )

        return messages

    def __eq__(self, other: object) -> bool:
        """Check equality with another object.

        Args:
            other (object):
                The object to compare with.

        Returns:
            bool:
                True if the objects are equal, False otherwise.

        """
        if self is other:
            return True

        if not isinstance(other, ControlFlow):
            return False

        return list(self._blocks) == list(other._blocks)
