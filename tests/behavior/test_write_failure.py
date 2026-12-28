"""A write that is not confirmed stops the control flow."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock

import pytest
from unitsnet_py import TemperatureUnits

from machine_data_model.behavior.control_flow import ControlFlow
from machine_data_model.behavior.execution_context import (
    ControlFlowStatus,
    ExecutionContext,
)
from machine_data_model.behavior.execution_error import ExecutionErrorCode
from machine_data_model.behavior.local_execution_node import (
    CallMethodNode,
    WaitConditionNode,
    WaitConditionOperator,
    WriteVariableNode,
)
from machine_data_model.data_model import DataModel
from machine_data_model.nodes.composite_method.composite_method_node import (
    CompositeMethodNode,
)
from machine_data_model.nodes.connectors.remote_resource import RemoteResource
from machine_data_model.nodes.subscription.variable_subscription import (
    VariableSubscription,
)
from machine_data_model.nodes.variable_node import NumericalVariableNode
from machine_data_model.protocols.frost_v1.frost_header import (
    FrostHeader,
    MethodMsgName,
    MsgNamespace,
    MsgType,
    VariableMsgName,
)
from machine_data_model.protocols.frost_v1.frost_message import FrostMessage
from machine_data_model.protocols.frost_v1.frost_payload import (
    ErrorCode,
    ErrorMessages,
    ErrorPayload,
    MethodPayload,
    VariablePayload,
)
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
from tests.behavior.test_wakeups_and_remote_write import remote_variable


@pytest.fixture
def steps() -> Iterator[Any]:
    """Return a function that lists the outcomes of the traced steps."""
    level = get_global_collector().level
    clear_traces()
    set_global_trace_level(TraceLevel.FULL)
    yield lambda: [
        event.details["execution_result"]
        for event in get_global_collector().get_events(
            TraceEventType.CONTROL_FLOW_STEP
        )
    ]
    set_global_trace_level(level)
    clear_traces()


def write_to(variable: NumericalVariableNode, value: Any) -> WriteVariableNode:
    node = WriteVariableNode(variable.name, value)
    node.set_ref_node(variable)
    return node


def two_writes(
    first: bool | Exception, strict: bool | None = None
) -> tuple[ControlFlow, NumericalVariableNode, MagicMock, MagicMock]:
    level, connector = remote_variable(True, 0.5)
    if isinstance(first, Exception):
        connector.write_node_value.side_effect = first
    else:
        connector.write_node_value.return_value = first
    other, other_connector = remote_variable(True, 0)
    cfg = ControlFlow(
        [write_to(level, 0.75), write_to(other, 1)], strict=strict
    )
    return cfg, level, connector, other_connector


def record_notifications(variable: NumericalVariableNode) -> list[Any]:
    notified: list[Any] = []
    variable.subscribe(
        VariableSubscription(
            "s", subscription_callback=lambda s, n, v: notified.append(v)
        )
    )
    return notified


class TestControlFlow:
    def test_unconfirmed_write_stops_the_flow(self, steps: Any) -> None:
        cfg, level, connector, other = two_writes(False)
        notified = record_notifications(level)
        context = ExecutionContext("c")

        cfg.execute(context)

        assert context.status is ControlFlowStatus.FAILED
        assert context.get_pc() == 0
        assert context.error is not None
        assert context.error.code is ExecutionErrorCode.WRITE_FAILED
        assert context.error.node == "/v"
        assert connector.write_node_value.call_count == 1
        assert other.write_node_value.call_count == 0
        assert level.read(force_remote_read=False) == 0.5
        assert notified == []
        assert steps() == [False]

    def test_confirmed_write_runs_both_steps_once(self, steps: Any) -> None:
        cfg, level, connector, other = two_writes(True)
        notified = record_notifications(level)
        context = ExecutionContext("c")

        cfg.execute(context)

        assert context.status is ControlFlowStatus.COMPLETED
        assert connector.write_node_value.call_count == 1
        assert other.write_node_value.call_count == 1
        assert level.read(force_remote_read=False) == 0.75
        assert notified == [0.75]
        assert steps() == [True, True]

    def test_transport_error_stops_the_flow(self, steps: Any) -> None:
        cfg, _, connector, other = two_writes(
            TimeoutError("late"), strict=False
        )
        context = ExecutionContext("c")

        cfg.execute(context)

        assert context.error is not None
        assert context.error.code is ExecutionErrorCode.UNEXPECTED_ERROR
        assert "TimeoutError" in context.error.message
        assert connector.write_node_value.call_count == 1
        assert other.write_node_value.call_count == 0
        assert steps() == [False]

    def test_failed_context_is_not_written_again(self) -> None:
        cfg, _, connector, other = two_writes(False)
        context = ExecutionContext("c")

        cfg.execute(context)
        cfg.execute(context)

        assert connector.write_node_value.call_count == 1
        assert other.write_node_value.call_count == 0

    def test_local_rejection_stops_the_flow(self) -> None:
        variable = NumericalVariableNode(name="v", value=1)
        variable.set_post_update_value_callback(lambda prev, curr: False)
        context = ExecutionContext("c")

        ControlFlow([write_to(variable, 5)]).execute(context)

        assert context.error is not None
        assert context.error.code is ExecutionErrorCode.WRITE_FAILED
        assert variable.read() == 1


class TestRejectedAfterTheRemoteWrite:
    """`post_update` runs after the machine was written."""

    def test_the_restore_is_a_second_write(self) -> None:
        cfg, level, connector, other = two_writes(True)
        level.set_post_update_value_callback(lambda prev, curr: False)
        context = ExecutionContext("c")

        cfg.execute(context)

        assert context.error is not None
        assert context.error.code is ExecutionErrorCode.WRITE_FAILED
        sent = [c.args[1] for c in connector.write_node_value.call_args_list]
        assert sent == [0.75, 0.5]
        assert other.write_node_value.call_count == 0

    def test_a_restore_that_raises_is_still_a_rejection(self) -> None:
        cfg, level, connector, _ = two_writes(True)
        connector.write_node_value.side_effect = [True, ConnectionError("x")]
        level.set_post_update_value_callback(lambda prev, curr: False)
        context = ExecutionContext("c")

        cfg.execute(context)

        assert context.error is not None
        assert context.error.code is ExecutionErrorCode.WRITE_FAILED
        # The machine keeps the new value, so does the cache.
        assert level.read(force_remote_read=False) == 0.75


class TestCallers:
    def build(self, wait: bool) -> tuple[DataModel, MagicMock]:
        model = DataModel(name="dm")
        go = NumericalVariableNode(id="go", name="go", value=0)
        level, connector = remote_variable(False, 0.5)
        nodes: list[Any] = [WriteVariableNode("v", 0.75)]
        if wait:
            nodes.insert(
                0, WaitConditionNode("go", 1, WaitConditionOperator.EQ)
            )
        child = CompositeMethodNode(
            id="child", name="child", cfg=ControlFlow(nodes)
        )
        parent = CompositeMethodNode(
            id="parent",
            name="parent",
            cfg=ControlFlow([CallMethodNode("child", [], {})]),
        )
        for node in (go, level, child, parent):
            model.root.add_child(node)
        model._register_nodes(model.root)
        # Registering looks the connector up by name: put the fake one back.
        level.set_connector(connector)
        return model, connector

    def test_error_reaches_the_caller(self) -> None:
        model, connector = self.build(wait=False)
        parent = model.get_node("parent")
        assert isinstance(parent, CompositeMethodNode)

        result = parent()

        assert result.error is not None
        assert result.error.code is ExecutionErrorCode.WRITE_FAILED
        assert result.error.origin is not None
        assert result.error.origin.endswith("v")
        assert result.return_values == {}
        assert connector.write_node_value.call_count == 1

    def test_error_after_a_wakeup_answers_the_request_once(self) -> None:
        model, connector = self.build(wait=True)
        manager = FrostProtocolMng(model)
        request = FrostMessage(
            sender="client",
            target="dm",
            identifier="1",
            correlation_id="corr",
            header=FrostHeader(
                type=MsgType.REQUEST,
                version=(1, 0, 0),
                namespace=MsgNamespace.METHOD,
                msg_name=MethodMsgName.INVOKE,
            ),
            payload=MethodPayload(node="parent"),
        )
        manager.handle_request(request)
        go = model.get_node("go")
        assert isinstance(go, NumericalVariableNode)

        go.write(1)
        go.write(0)
        go.write(1)

        assert connector.write_node_value.call_count == 1
        errors = [
            m.payload
            for m in manager.get_update_messages()
            if isinstance(m.payload, ErrorPayload)
        ]
        assert len(errors) == 1
        assert errors[0].error_code == ErrorCode.UNKNOWN
        assert errors[0].error_message.startswith(
            ErrorMessages.WRITE_FAILED.value
        )


class TestFrostVariableRequest:
    """A request is answered even if the machine cannot be reached."""

    def ask(
        self, name: VariableMsgName, connector: MagicMock, unit: Any = None
    ) -> FrostMessage:
        model = DataModel(name="dm")
        level = NumericalVariableNode(
            id="v",
            name="v",
            value=1,
            **({} if unit is None else {"measure_unit": unit}),
            connector_name="c",
        )
        level._remote_resource = RemoteResource("ns=1")
        model.root.add_child(level)
        model._register_nodes(model.root)
        level.set_connector(connector)
        answer = FrostProtocolMng(model).handle_request(
            FrostMessage(
                sender="client",
                target="dm",
                identifier="1",
                correlation_id="corr",
                header=FrostHeader(
                    type=MsgType.REQUEST,
                    version=(1, 0, 0),
                    namespace=MsgNamespace.VARIABLE,
                    msg_name=name,
                ),
                payload=VariablePayload(node="v", value=25),
            )
        )
        assert isinstance(answer, FrostMessage)
        assert answer.correlation_id == "corr"
        return answer

    @pytest.mark.parametrize(
        ("name", "operation"),
        [
            (VariableMsgName.WRITE, "write_node_value"),
            (VariableMsgName.READ, "read_node_value"),
        ],
    )
    def test_an_operation_that_raises_is_an_error(
        self, name: VariableMsgName, operation: str
    ) -> None:
        connector = MagicMock()
        getattr(connector, operation).side_effect = ConnectionError("host")

        answer = self.ask(name, connector)

        assert isinstance(answer.payload, ErrorPayload)
        # The detail of the exception is not sent.
        assert (
            answer.payload.error_message == ErrorMessages.UNEXPECTED_ERROR.value
        )
        assert getattr(connector, operation).call_count == 1

    @pytest.mark.parametrize("unit", [None, TemperatureUnits.DegreeCelsius])
    def test_a_confirmed_write_is_a_success_if_the_next_read_raises(
        self, unit: Any
    ) -> None:
        connector = MagicMock()
        connector.write_node_value.return_value = True
        connector.read_node_value.side_effect = ConnectionError("host")

        answer = self.ask(VariableMsgName.WRITE, connector, unit)

        assert isinstance(answer.payload, VariablePayload)
        # In the unit of the variable, not in the base unit of the cache.
        assert answer.payload.value == pytest.approx(25)
        assert connector.write_node_value.call_count == 1
