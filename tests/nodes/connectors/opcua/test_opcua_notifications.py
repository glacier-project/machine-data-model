"""A subscription callback can use the connector that delivers it.

Every wait has a deadline, also the disconnection at the end of each test, so a
regression is reported. The test server may still fail to stop afterwards.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Event, Thread
import time
from typing import Any

from asyncua import ua
from asyncua.sync import Server
import pytest

from machine_data_model.builder.data_model_builder import DataModelBuilder
from machine_data_model.nodes.connectors.opcua import (
    OpcuaConnector,
    OpcuaRemoteResourceSpec,
)
from machine_data_model.nodes.connectors.remote_resource import RemoteResource
from machine_data_model.protocols.frost_v1.frost_header import (
    FrostHeader,
    MethodMsgName,
    MsgNamespace,
    MsgType,
)
from machine_data_model.protocols.frost_v1.frost_message import FrostMessage
from machine_data_model.protocols.frost_v1.frost_payload import MethodPayload
from machine_data_model.protocols.frost_v1.frost_protocol_mng import (
    FrostProtocolMng,
)

DEADLINE = 5.0


def add_boolean(server: Server, name: str) -> Any:
    index = server.get_namespace_index("http://examples.freeopcua.github.io")
    return server.nodes.objects.add_variable(
        ua.NodeId(name, index), name, False
    )


def in_time(work: Callable[[], Any], what: str) -> None:
    """Run ``work`` on a daemon thread. Report its error, or that it hangs."""
    errors: list[BaseException] = []

    def run() -> None:
        try:
            work()
        except BaseException as error:
            errors.append(error)

    thread = Thread(target=run, daemon=True)
    thread.start()
    thread.join(DEADLINE)
    assert not thread.is_alive(), f"{what} is stuck"
    if errors:
        raise errors[0]


@contextmanager
def connect(port: int) -> Iterator[OpcuaConnector]:
    """A connector that is disconnected however the test ends."""
    connector = OpcuaConnector(name="c", ip="127.0.0.1", port=port)
    try:
        assert connector.connect()
        yield connector
    finally:
        in_time(connector.disconnect, "disconnecting")


def resource(node: Any) -> RemoteResource:
    return RemoteResource(
        "", OpcuaRemoteResourceSpec(node_id=node.nodeid.to_string())
    )


def subscribe(
    connector: OpcuaConnector, node: Any, callback: Callable[[Any, Any], None]
) -> None:
    """Subscribe on a daemon thread: the first notification can come first."""
    in_time(
        lambda: connector.subscribe_to_node_changes(resource(node), callback),
        "subscribing",
    )


class TestCallbacks:
    def test_a_callback_can_read_the_node(
        self, start_custom_opcua_server: tuple[Server, int]
    ) -> None:
        server, port = start_custom_opcua_server
        node = add_boolean(server, "n_read")
        seen: list[tuple[Any, Any]] = []
        done = Event()

        with connect(port) as connector:

            def callback(value: Any, _other: Any) -> None:
                seen.append((value, connector.read_node_value(resource(node))))
                if value:
                    done.set()

            subscribe(connector, node, callback)
            node.write_value(True)

            assert done.wait(DEADLINE), "reading from the callback is stuck"
            assert seen[-1] == (True, True)

    def test_a_callback_that_raises_does_not_stop_the_next(
        self,
        start_custom_opcua_server: tuple[Server, int],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        server, port = start_custom_opcua_server
        node = add_boolean(server, "n_raise")
        done = Event()

        def callback(value: Any, _other: Any) -> None:
            if not value:
                raise RuntimeError("bug")
            done.set()

        with connect(port) as connector:
            subscribe(connector, node, callback)
            node.write_value(True)
            assert done.wait(DEADLINE)
        assert "subscription callback of 'c' connector raised" in caplog.text

    @pytest.mark.parametrize("from_callback", [False, True])
    def test_disconnect_during_a_callback(
        self,
        start_custom_opcua_server: tuple[Server, int],
        from_callback: bool,
    ) -> None:
        server, port = start_custom_opcua_server
        node = add_boolean(server, f"n_disconnect_{from_callback}")
        entered, finished = Event(), Event()

        with connect(port) as connector:

            def callback(_value: Any, _other: Any) -> None:
                entered.set()
                if from_callback:
                    connector.disconnect()
                else:
                    time.sleep(0.2)
                    connector.read_node_value(resource(node))
                finished.set()

            subscribe(connector, node, callback)
            assert entered.wait(DEADLINE)
            if not from_callback:
                # The callback is still running, and this waits for it.
                in_time(connector.disconnect, "disconnecting")

            assert finished.wait(DEADLINE)


SERVICE = """
name: "unit"
connectors:
  - !!OpcuaConnector
    name: "s"
    ip: "127.0.0.1"
    port: {port}
root: !!FolderNode
  name: "unit"
  children:
    - !!BooleanVariableNode
      name: "busy"
      connector_name: "s"
      remote_resource_spec: !!OpcuaRemoteResourceSpec
        node_id: "{busy}"
    - !!AsyncMethodNode
      name: "begin"
      connector_name: "s"
      remote_resource_spec: !!OpcuaRemoteResourceSpec
        node_id: "{begin}"
    - !!CompositeMethodNode
      name: "service"
      cfg:
        - !!CallMethodNode
          method: "/unit/begin"
        - !!WaitConditionNode
          variable: "/unit/busy"
          operator: "=="
          rhs: true
        - !!WaitConditionNode
          variable: "/unit/busy"
          operator: "=="
          rhs: false
"""


class TestServiceOnARemoteMachine:
    def test_notifications_carry_the_service_to_its_end(
        self, start_custom_opcua_server: tuple[Server, int]
    ) -> None:
        server, port = start_custom_opcua_server
        busy = add_boolean(server, "s_busy")
        calls: list[int] = []

        def begin(parent: ua.NodeId) -> list[ua.Variant]:
            calls.append(1)
            return []

        method = server.nodes.objects.add_method(
            ua.NodeId("s_begin", busy.nodeid.NamespaceIndex),
            "s_begin",
            begin,
            [],
            [],
        )
        data_model = DataModelBuilder().from_string(
            SERVICE.format(
                port=port,
                busy=busy.nodeid.to_string(),
                begin=method.nodeid.to_string(),
            )
        )
        try:
            manager = FrostProtocolMng(data_model)
            started = manager.handle_request(
                FrostMessage(
                    sender="client",
                    target="unit",
                    identifier="1",
                    correlation_id="corr",
                    header=FrostHeader(
                        type=MsgType.REQUEST,
                        version=(1, 0, 0),
                        namespace=MsgNamespace.METHOD,
                        msg_name=MethodMsgName.INVOKE,
                    ),
                    payload=MethodPayload(node="/unit/service"),
                )
            )
            assert isinstance(started, FrostMessage)
            assert started.header.msg_name == MethodMsgName.STARTED

            busy.write_value(True)
            time.sleep(0.3)
            assert manager.get_update_messages() == []
            busy.write_value(False)

            answers: list[FrostMessage] = []
            limit = time.monotonic() + DEADLINE
            while not answers and time.monotonic() < limit:
                answers = manager.drain_update_messages()
                time.sleep(0.02)
            assert [a.header.msg_name for a in answers] == [
                MethodMsgName.COMPLETED
            ]
            assert calls == [1]
        finally:
            in_time(data_model.close, "closing")
