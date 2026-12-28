"""A control flow that chooses between two branches."""

from collections.abc import Iterator
from pathlib import Path
import random
from typing import Any

import pytest
import yaml

from machine_data_model.behavior.condition import (
    Condition,
    WaitConditionOperator,
)
from machine_data_model.behavior.control_flow import ControlFlow
from machine_data_model.behavior.control_flow_node import ControlFlowNode
from machine_data_model.behavior.execution_context import ExecutionContext
from machine_data_model.behavior.execution_error import ExecutionErrorCode
from machine_data_model.behavior.if_node import IfNode
from machine_data_model.behavior.local_execution_node import WriteVariableNode
from machine_data_model.builder.data_model_builder import DataModelBuilder
from machine_data_model.builder.data_model_dumper import DataModelDumper
from machine_data_model.data_model import DataModel
from machine_data_model.nodes.composite_method.composite_method_node import (
    CompositeMethodNode,
)
from machine_data_model.nodes.variable_node import (
    BooleanVariableNode,
    NumericalVariableNode,
    VariableNode,
)
from machine_data_model.protocols.frost_v1.frost_header import MethodMsgName
from machine_data_model.protocols.frost_v1.frost_protocol_mng import (
    FrostProtocolMng,
)
from machine_data_model.tracing import (
    TraceEventType,
    TraceLevel,
    clear_traces,
    get_global_collector,
    set_global_trace_level,
)
from tests.behavior.test_concurrent_wakeups import invoke
from tests.behavior.test_wakeups_and_remote_write import remote_variable

EXAMPLE = Path(__file__).parents[2] / "examples" / "if_else" / "if_else.yml"

SERVICE = """
name: "unit"
root: !!FolderNode
  name: "unit"
  children:
    - !!NumericalVariableNode {name: "level", initial_value: 0.4}
    - !!BooleanVariableNode {name: "ready", initial_value: false}
    - !!NumericalVariableNode {name: "low", initial_value: 0}
    - !!NumericalVariableNode {name: "high", initial_value: 0}
    - !!NumericalVariableNode {name: "after", initial_value: 0}
    - !!MethodNode {name: "stop"}
    - !!CompositeMethodNode
      name: "service"
      cfg:
        - !!IfNode
          condition: {variable: "/unit/level", operator: "<", rhs: 0.5}
          then:
            - !!WaitConditionNode
              variable: "/unit/ready"
              operator: "=="
              rhs: true
            - !!WriteVariableNode {variable: "/unit/low", value: 1}
          else:
            - !!WaitConditionNode
              variable: "/unit/ready"
              operator: "=="
              rhs: true
            - !!WriteVariableNode {variable: "/unit/high", value: 1}
        - !!WriteVariableNode {variable: "/unit/after", value: 1}
"""


@pytest.fixture
def steps() -> Iterator[Any]:
    """Return a function that lists the names of the traced steps."""
    level = get_global_collector().level
    clear_traces()
    set_global_trace_level(TraceLevel.FULL)
    yield lambda: [
        event.details["node_id"].split("/")[-1]
        for event in get_global_collector().get_events(
            TraceEventType.CONTROL_FLOW_STEP
        )
    ]
    set_global_trace_level(level)
    clear_traces()


def variable(data_model: DataModel, name: str) -> VariableNode:
    node = data_model.get_node(f"/unit/{name}")
    assert isinstance(node, VariableNode)
    return node


def values(data_model: DataModel, *names: str) -> list[Any]:
    return [variable(data_model, name).read() for name in names]


def service(data_model: DataModel, name: str) -> CompositeMethodNode:
    node = data_model.get_node(f"/unit/{name}")
    assert isinstance(node, CompositeMethodNode)
    return node


def write(target: VariableNode, value: Any) -> WriteVariableNode:
    node = WriteVariableNode(target.name, value)
    node.set_ref_node(target)
    return node


def decide(
    guard: VariableNode,
    op: WaitConditionOperator,
    rhs: Any,
    then: list[ControlFlowNode],
    other: list[ControlFlowNode],
) -> IfNode:
    node = IfNode(Condition(guard.name, op, rhs), then, other)
    node.set_ref_node(guard)
    return node


@pytest.mark.parametrize(("level", "written"), [(0.4, 0.75), (0.5, 0.25)])
def test_the_example_runs_one_branch_and_then_continues(
    steps: Any, level: float, written: float
) -> None:
    data_model = DataModelBuilder().from_string(EXAMPLE.read_text())
    variable(data_model, "level").write(level)

    result = service(data_model, "regulate")()

    assert result.error is None
    assert values(data_model, "level", "runs") == [written, 1]
    assert steps() == ["level", "level", "runs"]


def test_false_without_else_only_continues(steps: Any) -> None:
    level, after = (
        NumericalVariableNode(name="level", value=0.9),
        NumericalVariableNode(name="after", value=0),
    )
    cfg = ControlFlow(
        [
            decide(
                level, WaitConditionOperator.LT, 0.5, [write(level, 0.75)], []
            ),
            write(after, 1),
        ]
    )

    cfg.execute(ExecutionContext("c"))

    assert (level.read(), after.read()) == (0.9, 1)
    assert steps() == ["level", "after"]


class TestNoAnswer:
    """Without an answer nothing is written, not even by the `else` branch."""

    def run(self, node: IfNode, after: VariableNode) -> ExecutionContext:
        context = ExecutionContext("c")
        ControlFlow([node, write(after, 1)]).execute(context)
        assert after.read() == 0
        return context

    @pytest.mark.parametrize("rhs", [0.5, "high"])
    def test_no_data(self, rhs: Any) -> None:
        # Never received, or received but not comparable with a text.
        received = rhs == "high"
        level, connector = remote_variable(True, 0.4, received)
        after = NumericalVariableNode(name="after", value=0)

        context = self.run(
            decide(
                level,
                WaitConditionOperator.LT,
                rhs,
                [write(level, 0.75)],
                [write(level, 0.25)],
            ),
            after,
        )

        assert context.error is not None
        assert context.error.code is ExecutionErrorCode.NO_DATA
        connector.write_node_value.assert_not_called()

    @pytest.mark.parametrize(
        ("path", "rhs"), [("/unit/missing", 1), ("/unit/${name}", 1)]
    )
    def test_invalid_condition(self, path: str, rhs: Any) -> None:
        after = NumericalVariableNode(name="after", value=0)
        node = IfNode(
            Condition(path, WaitConditionOperator.EQ, rhs),
            [write(after, 1)],
            [write(after, 1)],
        )

        context = self.run(node, after)

        assert context.error is not None
        assert context.error.code is ExecutionErrorCode.INVALID_CONFIGURATION


def test_refused_write_in_a_branch_stops_the_flow() -> None:
    level, connector = remote_variable(True, 0.4)
    connector.write_node_value.return_value = False
    after = NumericalVariableNode(name="after", value=0)
    cfg = ControlFlow(
        [
            decide(
                level,
                WaitConditionOperator.LT,
                0.5,
                [write(level, 0.75), write(after, 1)],
                [write(after, 2)],
            ),
            write(after, 3),
        ]
    )
    context = ExecutionContext("c")

    cfg.execute(context)

    assert context.error is not None
    assert context.error.code is ExecutionErrorCode.WRITE_FAILED
    assert after.read() == 0
    assert connector.write_node_value.call_count == 1


class TestWaitInABranch:
    def test_the_guard_is_not_evaluated_again(self, steps: Any) -> None:
        manager = FrostProtocolMng(DataModelBuilder().from_string(SERVICE))
        data_model = manager.get_data_model()
        assert invoke(manager).header.msg_name == MethodMsgName.STARTED

        variable(data_model, "level").write(0.9)
        assert values(data_model, "low", "high", "after") == [0, 0, 0]
        variable(data_model, "ready").write(True)

        (answer,) = manager.drain_update_messages()
        assert answer.header.msg_name == MethodMsgName.COMPLETED
        assert values(data_model, "low", "high", "after") == [1, 0, 1]
        assert steps() == ["level", "ready", "ready", "low", "after"]

    def test_two_executions_choose_independently(self) -> None:
        data_model = DataModelBuilder().from_string(SERVICE)
        method = service(data_model, "service")
        ready = variable(data_model, "ready")
        first = method().return_values["@context_id"]
        variable(data_model, "level").write(0.9)
        second = method().return_values["@context_id"]
        assert len(ready.get_subscriptions()) == 2

        method.abort_context(first)

        (left,) = ready.get_subscriptions()
        assert left.subscriber_id == second
        ready.write(True)
        assert method.resume_execution(second).error is None
        assert values(data_model, "low", "high", "after") == [0, 1, 1]


def test_nested_decisions_match_a_direct_interpretation(steps: Any) -> None:
    """Random programs, compared with an interpreter of the nested lists."""
    rng = random.Random(0)
    flags = [
        BooleanVariableNode(name=f"flag{value}", value=value)
        for value in (False, True)
    ]
    names = iter(range(10**6))

    def block(depth: int, least: int) -> tuple[list[ControlFlowNode], Any]:
        """Return some nodes and the names of the steps they must run."""
        nodes: list[ControlFlowNode] = []
        expected: list[str] = []
        for _ in range(rng.randint(least, 3)):
            if depth and rng.random() < 0.6:
                flag = rng.choice(flags)
                then, if_true = block(depth - 1, 1)
                other, if_false = block(depth - 1, 0)
                nodes.append(
                    decide(flag, WaitConditionOperator.EQ, True, then, other)
                )
                expected += [flag.name, *(if_true if flag.read() else if_false)]
            else:
                name = f"n{next(names)}"
                nodes.append(
                    write(NumericalVariableNode(name=name, value=0), 1)
                )
                expected.append(name)
        return nodes, expected

    for _ in range(200):
        nodes, expected = block(3, 0)
        clear_traces()
        cfg = ControlFlow(nodes)
        context = ExecutionContext("c")

        cfg.execute(context)

        assert steps() == expected
        assert not context.is_active()
        assert context.get_pc() == len(cfg.nodes())


class TestYaml:
    @pytest.mark.parametrize(
        "text", [SERVICE, EXAMPLE.read_text()], ids=["service", "example"]
    )
    def test_dump_and_reload(self, text: str) -> None:
        data_model = DataModelBuilder().from_string(text)

        dumped = DataModelDumper(data_model).dump()
        reloaded = DataModelBuilder().from_string(dumped)

        assert reloaded == data_model
        assert DataModelDumper(reloaded).dump() == dumped
        (method,) = (
            node
            for node in reloaded.root
            if isinstance(node, CompositeMethodNode)
        )
        decision = method.cfg.blocks()[0]
        assert isinstance(decision, IfNode)
        assert decision.else_nodes

    def test_equality_covers_the_branches(self) -> None:
        changed = SERVICE.replace(
            '"/unit/high", value: 1', '"/unit/high", value: 2'
        )
        assert changed != SERVICE

        first, second = (
            service(DataModelBuilder().from_string(text), "service").cfg
            for text in (SERVICE, changed)
        )

        assert first != second

    @pytest.mark.parametrize(
        ("body", "message"),
        [
            ("{then: [*w]}", "condition must be a mapping"),
            ("{condition: {variable: x}, then: [*w]}", "Missing keys"),
            ("{condition: *c}", "'then' of an IfNode must be a list"),
            (
                "{condition: *c, then: []}",
                "'then' branch of an IfNode is empty",
            ),
            ("{condition: *c, then: [*w], else: 1}", "'else' of an IfNode"),
            ("{condition: *c, then: [{variable: x}]}", "not a control flow"),
            (
                "{condition: *c, then: [*w], elif: [*w]}",
                "Unexpected keys: elif",
            ),
        ],
    )
    def test_malformed(self, body: str, message: str) -> None:
        body = body.replace(
            "*w", "!!WriteVariableNode {variable: x, value: 1}"
        ).replace("*c", '{variable: x, operator: "==", rhs: 1}')
        with pytest.raises(ValueError, match=message):
            yaml.safe_load(f"!!IfNode {body}")

    def test_the_condition_must_name_a_variable(self) -> None:
        with pytest.raises(ValueError, match="'/unit/stop'.*not a variable"):
            DataModelBuilder().from_string(
                SERVICE.replace(
                    '"/unit/level", operator', '"/unit/stop", operator'
                )
            )

    def test_references_in_both_branches_are_checked(self) -> None:
        for name in ("low", "high"):
            with pytest.raises(AssertionError):
                DataModelBuilder().from_string(
                    SERVICE.replace(f'"/unit/{name}"', '"/unit/missing"')
                )
