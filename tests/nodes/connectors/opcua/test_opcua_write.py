"""Outcome of the writes of the OPC UA connector, on a local server.

Every test looks at the value held by the server on its own: what the
connector reports is about the confirmation, not about the machine.
"""

from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock, patch

from asyncua import Node, ua
from asyncua.sync import Server
from asyncua.ua import uaerrors
import pytest

from machine_data_model.behavior.control_flow import ControlFlow
from machine_data_model.behavior.execution_context import ExecutionContext
from machine_data_model.behavior.execution_error import ExecutionErrorCode
from machine_data_model.behavior.local_execution_node import (
    CallMethodNode,
    WriteVariableNode,
)
from machine_data_model.nodes.connectors.opcua import (
    OpcuaConnector,
    OpcuaRemoteResourceSpec,
)
from machine_data_model.nodes.connectors.opcua.opcua_connector import (
    _same_value,
)
from machine_data_model.nodes.connectors.remote_resource import RemoteResource
from machine_data_model.nodes.method_node import AsyncMethodNode
from machine_data_model.nodes.variable_node import NumericalVariableNode
from machine_data_model.tracing import (
    TraceEventType,
    TraceLevel,
    clear_traces,
    get_global_collector,
    set_global_trace_level,
)


@pytest.fixture
def connector(
    start_custom_opcua_server: tuple[Server, int],
) -> Iterator[OpcuaConnector]:
    _, port = start_custom_opcua_server
    connector = OpcuaConnector(name="c", ip="127.0.0.1", port=port)
    assert connector.connect()
    yield connector
    connector.disconnect()


@pytest.fixture
def failures() -> Iterator[Any]:
    """Return a function that lists the traced (phase, observed) pairs."""
    level = get_global_collector().level
    clear_traces()
    set_global_trace_level(TraceLevel.COMMUNICATION)
    yield lambda: [
        (event.details["phase"], event.details["observed"])
        for event in get_global_collector().get_events(
            TraceEventType.REMOTE_WRITE_FAILURE
        )
    ]
    set_global_trace_level(level)
    clear_traces()


def add_variable(
    server: Server, name: str, variant: ua.VariantType, writable: bool = True
) -> Any:
    index = server.get_namespace_index("http://examples.freeopcua.github.io")
    node = server.nodes.objects.add_variable(
        ua.NodeId(name, index), name, 0.5, variant
    )
    if writable:
        node.set_writable()
    return node


def remote_level(connector: OpcuaConnector, node: Any) -> NumericalVariableNode:
    level = NumericalVariableNode(
        id="level",
        name="level",
        value=0.5,
        connector_name="c",
        remote_resource_spec=OpcuaRemoteResourceSpec(
            node_id=node.nodeid.to_string()
        ),
    )
    level.set_connector(connector)
    level._remote_resource = RemoteResource.from_node(level)
    level._mark_received()
    return level


def client_node(
    connector: OpcuaConnector, level: NumericalVariableNode
) -> Node:
    """Return the client node the connector uses, to patch it alone.

    Patching the `Node` class would also break the server: it runs in this
    process and writes its own clock with the same methods.
    """
    node = connector._get_remote_resource(level.remote_resource)
    assert isinstance(node, Node)
    return node


def run_write(
    level: NumericalVariableNode, value: float
) -> tuple[ExecutionContext, NumericalVariableNode]:
    """Write the level in a flow whose second step writes a local variable."""
    after = NumericalVariableNode(name="after", value=0)
    first = WriteVariableNode("level", value)
    first.set_ref_node(level)
    second = WriteVariableNode("after", 1)
    second.set_ref_node(after)
    context = ExecutionContext("c")
    ControlFlow([first, second], strict=False).execute(context)
    return context, after


class TestSameValue:
    @pytest.mark.parametrize(
        ("written", "read", "variant", "same"),
        [
            (0.1, 0.10000000149011612, ua.VariantType.Float, True),
            (0.1, 0.10000000149011612, ua.VariantType.Double, False),
            (0.1, 0.2, ua.VariantType.Float, False),
            ([0.1], [0.10000000149011612], ua.VariantType.Float, True),
            (float("nan"), float("nan"), ua.VariantType.Double, True),
            (1, "x", ua.VariantType.Int32, False),
        ],
    )
    def test_same_value(
        self, written: Any, read: Any, variant: ua.VariantType, same: bool
    ) -> None:
        assert _same_value(written, read, variant) is same


class TestWriteOutcome:
    def test_float_node_confirms_a_rounded_value(
        self,
        start_custom_opcua_server: tuple[Server, int],
        connector: OpcuaConnector,
        failures: Any,
    ) -> None:
        node = add_variable(
            start_custom_opcua_server[0], "f", ua.VariantType.Float
        )

        context, after = run_write(remote_level(connector, node), 0.1)

        assert context.error is None
        assert node.read_value() == pytest.approx(0.1)
        assert after.read() == 1
        assert failures() == []

    def test_explicit_refusal(
        self,
        start_custom_opcua_server: tuple[Server, int],
        connector: OpcuaConnector,
        failures: Any,
    ) -> None:
        node = add_variable(
            start_custom_opcua_server[0],
            "ro",
            ua.VariantType.Double,
            writable=False,
        )

        context, after = run_write(remote_level(connector, node), 0.75)

        assert context.error is not None
        assert context.error.code is ExecutionErrorCode.WRITE_FAILED
        assert failures() == [("write", None)]
        assert after.read() == 0
        # Effect on the server: none.
        assert node.read_value() == 0.5

    @pytest.mark.parametrize(
        ("error", "code"),
        [
            (uaerrors.BadNotReadable(), ExecutionErrorCode.WRITE_FAILED),
            (uaerrors.BadTimeout(), ExecutionErrorCode.UNEXPECTED_ERROR),
        ],
    )
    def test_only_the_readback_fails(
        self,
        start_custom_opcua_server: tuple[Server, int],
        connector: OpcuaConnector,
        failures: Any,
        error: Exception,
        code: ExecutionErrorCode,
    ) -> None:
        node = add_variable(
            start_custom_opcua_server[0],
            f"rb_{type(error).__name__}",
            ua.VariantType.Double,
        )
        level = remote_level(connector, node)
        client = client_node(connector, level)
        write_value = AsyncMock(wraps=client.write_value)

        with (
            patch.object(client, "write_value", write_value),
            patch.object(client, "get_value", AsyncMock(side_effect=error)),
        ):
            context, after = run_write(level, 0.75)

        assert context.error is not None
        assert context.error.code is code
        assert failures() == [("readback", None)]
        assert write_value.await_count == 1
        assert after.read() == 0
        # Effect on the server: it holds the value, the cache does not.
        assert node.read_value() == 0.75
        assert level.read(force_remote_read=False) == 0.5

    def test_failed_initial_read_sends_nothing(
        self,
        start_custom_opcua_server: tuple[Server, int],
        connector: OpcuaConnector,
        failures: Any,
    ) -> None:
        node = add_variable(
            start_custom_opcua_server[0], "ir", ua.VariantType.Double
        )
        level = remote_level(connector, node)
        with patch.object(
            client_node(connector, level),
            "read_data_value",
            AsyncMock(side_effect=uaerrors.BadNotReadable()),
        ):
            context, _ = run_write(level, 0.75)

        assert context.error is not None
        assert context.error.code is ExecutionErrorCode.WRITE_FAILED
        assert failures() == [("initial_read", None)]
        assert node.read_value() == 0.5

    def test_different_value_is_reported_with_what_was_observed(
        self,
        start_custom_opcua_server: tuple[Server, int],
        connector: OpcuaConnector,
        failures: Any,
    ) -> None:
        node = add_variable(
            start_custom_opcua_server[0], "diff", ua.VariantType.Double
        )
        level = remote_level(connector, node)
        with patch.object(
            client_node(connector, level),
            "get_value",
            AsyncMock(return_value=0.6),
        ):
            context, _ = run_write(level, 0.75)

        assert context.error is not None
        assert context.error.code is ExecutionErrorCode.WRITE_FAILED
        assert failures() == [("readback", 0.6)]

    @pytest.mark.parametrize("cause", [TimeoutError, ConnectionResetError])
    def test_request_without_an_answer_raises(
        self,
        start_custom_opcua_server: tuple[Server, int],
        connector: OpcuaConnector,
        failures: Any,
        cause: type[OSError],
    ) -> None:
        node = add_variable(
            start_custom_opcua_server[0],
            f"na_{cause.__name__}",
            ua.VariantType.Double,
        )
        # What asyncua raises when a request gets no answer.
        error = uaerrors.UaError("Failed to send request to OPC UA server")
        error.__cause__ = cause()
        expected = TimeoutError if cause is TimeoutError else ConnectionError
        level = remote_level(connector, node)
        with (
            patch.object(
                client_node(connector, level),
                "write_value",
                AsyncMock(side_effect=error),
            ),
            pytest.raises(expected, match="writing"),
        ):
            level.write(0.75)

        assert failures() == [("write", None)]


class TestMethodWithoutOutputs:
    def test_begin_is_invoked_once_and_does_not_mean_completion(
        self,
        start_custom_opcua_server: tuple[Server, int],
        connector: OpcuaConnector,
    ) -> None:
        server, _ = start_custom_opcua_server
        busy = add_variable(server, "busy", ua.VariantType.Double)
        received: list[int] = []

        def begin(parent: ua.NodeId, count: ua.Variant) -> list[ua.Variant]:
            received.append(count.Value)
            return []

        index = server.get_namespace_index(
            "http://examples.freeopcua.github.io"
        )
        remote = server.nodes.objects.add_method(
            ua.NodeId("begin", index),
            "begin",
            begin,
            [ua.VariantType.Int64],
            [],
        )
        method = AsyncMethodNode(
            name="begin",
            parameters=[NumericalVariableNode(name="count", value=0)],
            connector_name="c",
            remote_resource_spec=OpcuaRemoteResourceSpec(
                node_id=remote.nodeid.to_string()
            ),
        )
        method.set_connector(connector)
        method._remote_resource = RemoteResource.from_node(method)
        call = CallMethodNode("begin", [2], {})
        call.set_ref_node(method)
        context = ExecutionContext("c")

        ControlFlow([call]).execute(context)

        assert context.error is None
        assert received == [2]
        # The answer of the call says nothing about the end of the cycle: the
        # variable that tells it did not move.
        assert busy.read_value() == 0.5
