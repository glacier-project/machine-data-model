"""A variable changed by another thread always wakes the waiting service.

The change is injected exactly in the window under test. The changing thread
is joined there: it must never wait for the thread that runs the service.
"""

from threading import Thread
from typing import Any

import pytest

from machine_data_model.builder.data_model_builder import DataModelBuilder
from machine_data_model.nodes.composite_method.composite_method_node import (
    CompositeMethodNode,
)
from machine_data_model.nodes.variable_node import VariableNode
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

MODEL = """
name: "unit"
root: !!FolderNode
  name: "unit"
  children:
    - !!BooleanVariableNode
      name: "ready"
      initial_value: false
    - !!NumericalVariableNode
      name: "steps"
      initial_value: 0
    - !!CompositeMethodNode
      name: "service"
      cfg:
        - !!WaitConditionNode
          variable: "/unit/ready"
          operator: "=="
          rhs: true
        - !!WriteVariableNode
          variable: "/unit/steps"
          value: 1
"""


def set_ready(manager: FrostProtocolMng) -> None:
    ready = manager.get_data_model().get_node("/unit/ready")
    assert isinstance(ready, VariableNode)
    thread = Thread(target=ready.write, args=(True,), daemon=True)
    thread.start()
    thread.join(5)
    assert not thread.is_alive(), "the changing thread is stuck"


def invoke(manager: FrostProtocolMng) -> FrostMessage:
    answer = manager.handle_request(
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
    assert isinstance(answer, FrostMessage)
    return answer


@pytest.mark.parametrize(
    "owner, function",
    [
        # Subscribed, but the request is not registered yet.
        (CompositeMethodNode, "set_context_subscription_callback"),
        # The condition was read as false, but nobody is subscribed yet.
        (VariableNode, "subscribe"),
    ],
)
def test_a_change_while_the_service_starts_is_not_lost(
    monkeypatch: pytest.MonkeyPatch, owner: type, function: str
) -> None:
    manager = FrostProtocolMng(DataModelBuilder().from_string(MODEL))
    original = getattr(owner, function)

    def change_first(self: Any, *args: Any) -> Any:
        monkeypatch.setattr(owner, function, original)
        set_ready(manager)
        return original(self, *args)

    monkeypatch.setattr(owner, function, change_first)

    answers = [invoke(manager), *manager.drain_update_messages()]

    assert answers[-1].header.msg_name == MethodMsgName.COMPLETED
    assert answers[-1].correlation_id == "corr"
    assert manager._running_methods == {}
    steps = manager.get_data_model().get_node("/unit/steps")
    assert isinstance(steps, VariableNode)
    assert steps.read() == 1
