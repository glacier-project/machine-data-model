"""Decision node of the control flow graph."""

from collections.abc import Sequence

from typing_extensions import override

from machine_data_model.behavior.condition import (
    Condition,
    ConditionError,
    ConditionResult,
)
from machine_data_model.behavior.control_flow_node import (
    ControlFlowNode,
    ExecutionNodeResult,
    NodeStatus,
    execution_error,
)
from machine_data_model.behavior.execution_context import ExecutionContext
from machine_data_model.behavior.execution_error import (
    ExecutionError,
    ExecutionErrorCode,
)
from machine_data_model.behavior.local_execution_node import LocalExecutionNode
from machine_data_model.nodes.data_model_node import DataModelNode
from machine_data_model.nodes.variable_node import VariableNode
from machine_data_model.tracing import trace_control_flow_step


class IfNode(LocalExecutionNode):
    """Runs one of two branches, chosen by a condition on a variable.

    The condition is evaluated once, when the node is reached, on the cached
    value of the variable, like `requires`. A wait inside a branch resumes in
    that branch even if the condition changed in the meantime. After the branch
    the control flow continues with the node that follows this one.

    A condition without data (for example a remote variable that never
    received a value) fails the execution: it is not a condition that does not
    hold, so the `else` branch does not run.

    Attributes:
        condition (Condition):
            The guard.
        then_nodes (Sequence[ControlFlowNode]):
            The nodes to run if the condition holds.
        else_nodes (Sequence[ControlFlowNode]):
            The nodes to run if it does not. Empty to just continue.

    """

    def __init__(
        self,
        condition: Condition,
        then_nodes: Sequence[ControlFlowNode],
        else_nodes: Sequence[ControlFlowNode] = (),
    ):
        """Initialize a new IfNode instance.

        Args:
            condition (Condition):
                The guard. It can use `${name}` for a value of the context.
            then_nodes (Sequence[ControlFlowNode]):
                The nodes to run if the condition holds, at least one.
            else_nodes (Sequence[ControlFlowNode]):
                The nodes to run if the condition does not hold.

        Raises:
            ValueError:
                If `then_nodes` is empty or a branch holds something that is
                not a control flow node.

        """
        if not then_nodes:
            raise ValueError("the 'then' branch of an IfNode is empty")
        for node in (*then_nodes, *else_nodes):
            if not isinstance(node, ControlFlowNode):
                raise ValueError(
                    "a branch of an IfNode holds a "
                    f"{type(node).__name__}, not a control flow node"
                )
        super().__init__(node=condition.variable)
        self.condition = condition
        self.then_nodes = then_nodes
        self.else_nodes = else_nodes

    @override
    def branches(
        self,
    ) -> tuple[Sequence[ControlFlowNode], Sequence[ControlFlowNode]]:
        """Return the `then` and the `else` nodes."""
        return self.then_nodes, self.else_nodes

    @override
    def set_ref_node(self, ref_node: DataModelNode) -> None:
        """Set the variable of the condition.

        Args:
            ref_node (DataModelNode):
                The node the condition refers to.

        Raises:
            ValueError:
                If the node is not a variable.

        """
        if not isinstance(ref_node, VariableNode):
            raise ValueError(
                f"the condition of an IfNode refers to '{self.node}', which "
                "is not a variable"
            )
        super().set_ref_node(ref_node)

    @override
    def execute(self, context: ExecutionContext) -> ExecutionNodeResult:
        """Evaluate the condition and choose a branch.

        Args:
            context (ExecutionContext):
                The context of the control flow graph.

        Returns:
            ExecutionNodeResult:
                A success that tells the branch to run, or a failure with
                `NO_DATA` or `INVALID_CONFIGURATION`.

        """
        error: ExecutionError | None = None
        take_else = False
        try:
            outcome = self.condition.evaluate(
                self.get_data_model_node or (lambda _path: self._ref_node),
                context,
            )
        except ConditionError as exp:
            error = self._error(
                ExecutionErrorCode.INVALID_CONFIGURATION, exp.message
            )
        except KeyError as exp:
            name = exp.args[0] if exp.args else "?"
            error = self._error(
                ExecutionErrorCode.INVALID_CONFIGURATION,
                f"unknown value '{name}'",
            )
        else:
            take_else = outcome.result is ConditionResult.FAILED
            if outcome.result is ConditionResult.NO_DATA:
                error = self._error(
                    ExecutionErrorCode.NO_DATA,
                    outcome.message,
                    outcome.observed,
                )

        trace_control_flow_step(
            node_id=self.node,
            node_type=type(self).__name__,
            execution_result=error is None,
            program_counter=context.get_pc(),
            source=context.id(),
            data_model_id=self.get_data_model_id(),
        )
        if error is not None:
            return execution_error(error)
        return ExecutionNodeResult(NodeStatus.SUCCESS, take_else=take_else)

    def _error(
        self,
        code: ExecutionErrorCode,
        problem: str,
        observed: str | None = None,
    ) -> ExecutionError:
        """Build the error of a condition that gives no answer."""
        return ExecutionError(
            code,
            f"no branch chosen: {problem}",
            node=self.node,
            observed=observed,
        )

    def __eq__(self, other: object) -> bool:
        """Check equality with another object.

        Args:
            other (object):
                The object to compare with.

        Returns:
            bool:
                True if the condition and both branches are equal.

        """
        if self is other:
            return True

        if not isinstance(other, IfNode):
            return False

        return (
            self.condition == other.condition
            and list(self.then_nodes) == list(other.then_nodes)
            and list(self.else_nodes) == list(other.else_nodes)
        )
