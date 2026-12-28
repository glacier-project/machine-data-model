"""The outcome of a publish, against a minimal broker on a local socket."""

from collections.abc import Iterator
from contextlib import suppress
import socket
import struct
from threading import Event, Thread
import time
from typing import Any

import aiomqtt
import pytest

from machine_data_model.builder.data_model_builder import DataModelBuilder
from machine_data_model.nodes.connectors.mqtt import (
    MqttConnector,
    MqttRemoteResourceSpec,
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
from machine_data_model.tracing import (
    TraceEventType,
    TraceLevel,
    clear_traces,
    get_global_collector,
    set_global_trace_level,
)

DEADLINE = 5.0


class Broker:
    """Just enough MQTT 3.1.1: one client at a time, QoS 0 and 1."""

    def __init__(self) -> None:
        self.received: list[tuple[str, bytes]] = []
        self.acknowledge = True
        self.subscribed = Event()
        self._server = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._server.getsockname()[1]
        self._client: socket.socket | None = None
        self._thread = Thread(target=self._run, daemon=True)
        self._thread.start()

    def _read(self, size: int) -> bytes:
        assert self._client is not None
        data = b""
        while len(data) < size:
            chunk = self._client.recv(size - len(data))
            if not chunk:
                raise OSError("closed")
            data += chunk
        return data

    def _run(self) -> None:
        while True:
            try:
                self._client, _ = self._server.accept()
            except OSError:
                return
            try:
                while True:
                    self._answer(self._client)
            except OSError:
                pass

    def _answer(self, client: socket.socket) -> None:
        head = self._read(1)[0]
        # Every packet of these tests is shorter than 128 bytes.
        body = self._read(self._read(1)[0])
        kind, qos = head >> 4, (head >> 1) & 3
        if kind == 1:  # CONNECT
            client.sendall(b"\x20\x02\x00\x00")
        elif kind == 3:  # PUBLISH
            end = 2 + int(struct.unpack("!H", body[:2])[0])
            payload = body[end + (2 if qos else 0) :]
            self.received.append((body[2:end].decode(), payload))
            if qos and self.acknowledge:
                client.sendall(b"\x40\x02" + body[end : end + 2])
        elif kind == 8:  # SUBSCRIBE
            client.sendall(b"\x90\x03" + body[:2] + b"\x00")
            self.subscribed.set()

    def publish(self, topic: str, payload: bytes) -> None:
        assert self._client is not None
        body = struct.pack("!H", len(topic)) + topic.encode() + payload
        self._client.sendall(bytes([0x30, len(body)]) + body)

    def drop(self) -> None:
        assert self._client is not None
        self._client.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        """End the thread. Closing a socket does not wake who waits on it."""
        # First the server, so that no client comes in after this.
        for waiting in (self._server, self._client):
            if waiting is not None:
                # The other side may have closed it already.
                with suppress(OSError):
                    waiting.shutdown(socket.SHUT_RDWR)
        self._thread.join(DEADLINE)
        self._server.close()
        if self._client is not None:
            self._client.close()
        assert not self._thread.is_alive(), "the broker is stuck"


@pytest.fixture
def broker() -> Iterator[Broker]:
    broker = Broker()
    yield broker
    broker.close()


@pytest.fixture
def traces() -> Iterator[None]:
    clear_traces()
    set_global_trace_level(TraceLevel.FULL)
    yield
    set_global_trace_level(TraceLevel.NONE)
    clear_traces()


def failed_phases() -> list[str]:
    return [
        event.details["phase"]
        for event in get_global_collector().events
        if event.event_type is TraceEventType.REMOTE_WRITE_FAILURE
    ]


def connect(broker: Broker, qos: int, timeout: float = 2.0) -> MqttConnector:
    connector = MqttConnector(name="m", port=broker.port, qos=qos)
    assert connector.connect()
    assert connector.client is not None
    connector.client.timeout = timeout
    return connector


def resource(topic: str) -> RemoteResource:
    return RemoteResource(topic, MqttRemoteResourceSpec(topic=topic))


@pytest.mark.usefixtures("traces")
class TestOutcome:
    @pytest.mark.parametrize("qos", [0, 1])
    def test_confirmed(self, broker: Broker, qos: int) -> None:
        connector = connect(broker, qos)

        assert connector.write_node_value(resource("out"), 1) is True
        connector.disconnect()
        assert failed_phases() == []

    def test_no_acknowledgment(self, broker: Broker) -> None:
        broker.acknowledge = False
        connector = connect(broker, qos=1, timeout=0.2)

        with pytest.raises(TimeoutError, match="publishing 'out'"):
            connector.write_node_value(resource("out"), 1)

        assert broker.received == [("out", b"1")]
        assert failed_phases() == ["write"]
        connector.disconnect()

    @pytest.mark.parametrize("qos", [0, 1])
    def test_lost_connection(self, broker: Broker, qos: int) -> None:
        connector = connect(broker, qos)
        broker.drop()
        time.sleep(0.2)

        with pytest.raises(ConnectionError, match="publishing 'out'"):
            connector.write_node_value(resource("out"), 1)

        assert broker.received == []
        assert failed_phases() == ["write"]
        connector.disconnect()

    def test_other_refusals_are_not_exceptions(
        self, broker: Broker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        connector = connect(broker, qos=0)

        async def refuse(*_args: Any, **_kwargs: Any) -> None:
            raise aiomqtt.MqttError("queue full")

        monkeypatch.setattr(connector.client, "publish", refuse)

        assert connector.write_node_value(resource("out"), 1) is False
        assert failed_phases() == ["write"]
        connector.disconnect()


class TestPublishFromANotification:
    @pytest.mark.parametrize("qos", [0, 1])
    def test_a_callback_can_publish(self, broker: Broker, qos: int) -> None:
        connector = connect(broker, qos)
        results: list[bool] = []
        done = Event()

        def callback(value: Any, _other: Any) -> None:
            try:
                results.append(
                    connector.write_node_value(resource("out"), value)
                )
            finally:
                done.set()

        connector.subscribe_to_node_changes(resource("in"), callback)
        broker.publish("in", b"7")

        assert done.wait(DEADLINE)
        assert results == [True]
        connector.disconnect()
        assert broker.received == [("out", b"7")]

    def test_notifications_go_on_after_a_reconnection(
        self, broker: Broker
    ) -> None:
        connector = connect(broker, qos=0)
        done = Event()
        connector.subscribe_to_node_changes(
            resource("in"), lambda _value, _other: done.set()
        )
        assert connector.disconnect()
        assert connector.connect()

        broker.publish("in", b"1")

        assert done.wait(DEADLINE)
        connector.disconnect()

    def test_a_service_waits_and_then_publishes(self, broker: Broker) -> None:
        data_model = DataModelBuilder().from_string(
            f"""
name: "unit"
connectors:
  - !!MqttConnector
    name: "m"
    ip: "127.0.0.1"
    port: {broker.port}
    qos: 1
root: !!FolderNode
  name: "unit"
  children:
    - !!BooleanVariableNode
      name: "ready"
      connector_name: "m"
      remote_resource_spec: !!MqttRemoteResourceSpec
        topic: "ready"
    - !!BooleanVariableNode
      name: "start"
      connector_name: "m"
      remote_resource_spec: !!MqttRemoteResourceSpec
        topic: "start"
        publish_topic: "start/set"
    - !!CompositeMethodNode
      name: "service"
      cfg:
        - !!WaitConditionNode
          variable: "/unit/ready"
          operator: "=="
          rhs: true
        - !!WriteVariableNode
          variable: "/unit/start"
          value: true
"""
        )
        manager = FrostProtocolMng(data_model)
        broker.publish("ready", b"false")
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

        broker.publish("ready", b"true")

        answers: list[FrostMessage] = []
        limit = time.monotonic() + DEADLINE
        while not answers and time.monotonic() < limit:
            answers = manager.drain_update_messages()
            time.sleep(0.02)
        assert [a.header.msg_name for a in answers] == [MethodMsgName.COMPLETED]
        assert broker.received == [("start/set", b"true")]
        data_model.close()
