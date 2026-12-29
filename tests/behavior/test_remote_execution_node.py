import random
from typing import Any
import uuid

import pytest

from machine_data_model.behavior.execution_context import (
    ExecutionContext,
)
from machine_data_model.behavior.local_execution_node import (
    WaitConditionOperator,
)
from machine_data_model.behavior.remote_execution_node import (
    CallRemoteMethodNode,
    ReadRemoteVariableNode,
    WaitRemoteEventNode,
    WriteRemoteVariableNode,
)
from machine_data_model.nodes.method_node import AsyncMethodNode, MethodNode
from machine_data_model.nodes.variable_node import (
    StringVariableNode,
    VariableNode,
)
from machine_data_model.protocols.frost_v1.frost_header import (
    MethodMsgName,
    MsgNamespace,
    MsgType,
    VariableMsgName,
)
from machine_data_model.protocols.frost_v1.frost_message_builder import (
    FrostMessageBuilder,
)
from machine_data_model.protocols.frost_v1.frost_payload import (
    MethodPayload,
    VariablePayload,
)
from tests import (
    get_default_kwargs,
    get_dummy_method_node,
    get_random_boolean_node,
    get_random_numerical_node,
    get_random_string_node,
)


class TestRemoteExecutionNode:
    @pytest.mark.parametrize(
        "method_node",
        [
            get_dummy_method_node(method_types=[AsyncMethodNode]),
        ],
    )
    def test_call_remote_node(self, method_node: MethodNode) -> None:
        context = ExecutionContext(str(uuid.uuid4()))
        sender = "local"
        target = "remote"
        kwargs = get_default_kwargs(method_node)

        c_remote_node = CallRemoteMethodNode(
            method_node=method_node.qualified_name,
            args=[],
            kwargs=kwargs,
            remote_id=target,
        )
        c_remote_node.set_message_builder(
            FrostMessageBuilder(sender=sender, protocol_version=(1, 0, 0))
        )
        ret = c_remote_node.execute(context)
        msgs = ret.messages

        # should not complete as there is no remote execution environment
        assert not ret.success
        assert len(msgs) == 1
        msg = msgs[0]

        assert msg.sender == sender
        assert msg.target == target
        assert msg.header.matches(
            _type=MsgType.REQUEST,
            _namespace=MsgNamespace.METHOD,
            _msg_name=MethodMsgName.INVOKE,
        )
        assert isinstance(msg.payload, MethodPayload)
        assert msg.payload.node == method_node.qualified_name
        # check args and kwargs
        assert msg.payload.args == []
        assert msg.payload.kwargs == kwargs

    @pytest.mark.parametrize(
        "method_node",
        [
            get_dummy_method_node(method_types=[AsyncMethodNode]),
        ],
    )
    def test_call_remote_node_validate_response(
        self, method_node: MethodNode
    ) -> None:
        context = ExecutionContext(str(uuid.uuid4()))
        sender = "local"
        target = "remote"
        kwargs = get_default_kwargs(method_node)

        c_remote_node = CallRemoteMethodNode(
            method_node=method_node.qualified_name,
            args=[],
            kwargs=kwargs,
            remote_id=target,
        )
        c_remote_node.set_message_builder(
            FrostMessageBuilder(sender=sender, protocol_version=(1, 0, 0))
        )
        ret = c_remote_node.execute(context)
        msg = ret.messages[0]

        # create a valid response message
        assert isinstance(msg.payload, MethodPayload)
        assert len(method_node.returns) > 0
        message_builder = FrostMessageBuilder(
            sender=msg.target, protocol_version=(1, 0, 0)
        )
        response = message_builder.build_method_completed_message(
            target=sender,
            node=method_node.qualified_name,
            args=[],
            kwargs=kwargs,
            ret={param.name: param.read() for param in method_node.returns},
            correlation_id=msg.correlation_id,
        )
        is_valid = c_remote_node.handle_response(context, response)
        assert is_valid

        # try resume the execution
        ret = c_remote_node.execute(context)
        assert ret.success
        assert not ret.messages
        # check that the return values are set in the context
        for param in method_node.returns:
            assert param.read() == context.get_value(param.name)

    def test_call_remote_node_store_as(self) -> None:
        method_node = get_dummy_method_node(method_types=[AsyncMethodNode])
        renamed, *kept = method_node.returns
        assert kept, "the check needs a return value that keeps its name"
        context = ExecutionContext(str(uuid.uuid4()))
        c_remote_node = CallRemoteMethodNode(
            method_node=method_node.qualified_name,
            remote_id="remote",
            args=[],
            kwargs={},
            store_as={renamed.name: "renamed"},
        )
        c_remote_node.set_message_builder(
            FrostMessageBuilder(sender="local", protocol_version=(1, 0, 0))
        )
        msg = c_remote_node.execute(context).messages[0]
        response = FrostMessageBuilder(
            sender="remote", protocol_version=(1, 0, 0)
        ).build_method_completed_message(
            target="local",
            node=method_node.qualified_name,
            args=[],
            kwargs={},
            ret={param.name: param.read() for param in method_node.returns},
            correlation_id=msg.correlation_id,
        )

        assert c_remote_node.handle_response(context, response)
        assert c_remote_node.execute(context).success

        assert context.get_value("renamed") == renamed.read()
        assert not context.has_value(renamed.name)
        for param in kept:
            assert context.get_value(param.name) == param.read()

    @pytest.mark.parametrize(
        "variable_node",
        [
            get_random_numerical_node(),
            get_random_boolean_node(),
            get_random_string_node(),
        ],
    )
    def test_read_remote_node(self, variable_node: VariableNode) -> None:
        context = ExecutionContext(str(uuid.uuid4()))
        sender = "local"
        target = "remote"
        store_as = variable_node.name

        r_remote_node = ReadRemoteVariableNode(
            variable_node=variable_node.qualified_name,
            remote_id=target,
            store_as=store_as,
        )
        r_remote_node.set_message_builder(
            FrostMessageBuilder(sender=sender, protocol_version=(1, 0, 0))
        )
        ret = r_remote_node.execute(context)
        msgs = ret.messages

        # should not complete as there is no remote execution environment
        assert not ret.success
        assert len(msgs) == 1
        msg = msgs[0]

        assert msg.sender == sender
        assert msg.target == target
        assert msg.header.matches(
            _type=MsgType.REQUEST,
            _namespace=MsgNamespace.VARIABLE,
            _msg_name=VariableMsgName.READ,
        )
        assert isinstance(msg.payload, VariablePayload)
        assert msg.payload.node == variable_node.qualified_name
        assert msg.payload.value is None

    @pytest.mark.parametrize(
        "variable_node",
        [
            get_random_numerical_node(),
            get_random_boolean_node(),
            get_random_string_node(),
        ],
    )
    def test_read_remote_node_validate_response(
        self, variable_node: VariableNode
    ) -> None:
        context = ExecutionContext(str(uuid.uuid4()))
        sender = "local"
        target = "remote"
        store_as = variable_node.name

        r_remote_node = ReadRemoteVariableNode(
            variable_node=variable_node.qualified_name,
            remote_id=target,
            store_as=store_as,
        )
        r_remote_node.set_message_builder(
            FrostMessageBuilder(sender=sender, protocol_version=(1, 0, 0))
        )
        ret = r_remote_node.execute(context)
        msg = ret.messages[0]

        assert isinstance(msg.payload, VariablePayload)
        assert msg.payload.node == variable_node.qualified_name
        # create a valid response message
        message_builder = FrostMessageBuilder(
            sender=msg.target, protocol_version=(1, 0, 0)
        )
        response = message_builder.build_read_variable_response_message(
            target=sender,
            node=variable_node.qualified_name,
            value=variable_node.read(),
            correlation_id=context.active_request,
        )
        assert response.sender == target and response.target == sender
        is_valid = r_remote_node.handle_response(context, response)
        assert is_valid

        # try resume the execution
        ret = r_remote_node.execute(context)
        assert ret.success
        assert not ret.messages
        # check that the return values are set in the context
        assert context.get_value(store_as) == variable_node.read()

    @pytest.mark.parametrize(
        "variable_node,value",
        [
            [get_random_numerical_node(), random.randint(0, 100)],
            [get_random_boolean_node(), random.choice([True, False])],
            [get_random_string_node(), random.choice(["a", "b", "c"])],
        ],
    )
    def test_write_remote_node(
        self, variable_node: VariableNode, value: Any
    ) -> None:
        context = ExecutionContext(str(uuid.uuid4()))
        sender = "local"
        target = "remote"
        variable_name = "${" + variable_node.name + "}"
        context.set_value(variable_node.name, value)

        w_remote_node = WriteRemoteVariableNode(
            variable_node=variable_node.qualified_name,
            remote_id=target,
            value=variable_name,
        )
        w_remote_node.set_message_builder(
            FrostMessageBuilder(sender=sender, protocol_version=(1, 0, 0))
        )
        ret = w_remote_node.execute(context)
        msgs = ret.messages

        # should not complete as there is no remote execution environment
        assert not ret.success
        assert len(msgs) == 1
        msg = msgs[0]

        assert msg.sender == sender
        assert msg.target == target
        assert msg.header.matches(
            _type=MsgType.REQUEST,
            _namespace=MsgNamespace.VARIABLE,
            _msg_name=VariableMsgName.WRITE,
        )
        assert isinstance(msg.payload, VariablePayload)
        assert msg.payload.node == variable_node.qualified_name
        assert msg.payload.value == value

    @pytest.mark.parametrize(
        "variable_node,value",
        [
            [get_random_numerical_node(), random.randint(0, 100)],
            [get_random_boolean_node(), random.choice([True, False])],
            [get_random_string_node(), random.choice(["a", "b", "c"])],
        ],
    )
    def test_write_remote_node_validate_response(
        self, variable_node: VariableNode, value: Any
    ) -> None:
        context = ExecutionContext(str(uuid.uuid4()))
        sender = "local"
        target = "remote"
        variable_name = f"${variable_node.name}"
        context.set_value(variable_node.name, value)

        w_remote_node = WriteRemoteVariableNode(
            variable_node=variable_node.qualified_name,
            remote_id=target,
            value=variable_name,
        )
        w_remote_node.set_message_builder(
            FrostMessageBuilder(sender=sender, protocol_version=(1, 0, 0))
        )
        ret = w_remote_node.execute(context)
        msg = ret.messages[0]

        # create a valid response message
        message_builder = FrostMessageBuilder(
            sender=msg.target, protocol_version=(1, 0, 0)
        )
        response = message_builder.build_write_variable_response_message(
            target=sender,
            node=variable_node.qualified_name,
            correlation_id=msg.correlation_id,
            value=variable_node.read(),
        )
        is_valid = w_remote_node.handle_response(context, response)
        assert is_valid, "Response should be valid"

        # try resume the execution
        ret = w_remote_node.execute(context)
        assert ret.success
        assert not ret.messages

    @pytest.mark.parametrize(
        "variable_node, rhs",
        [
            [get_random_numerical_node(), random.randint(0, 100)],
            [get_random_boolean_node(), random.choice([True, False])],
            [get_random_string_node(), random.choice(["a", "b", "c"])],
        ],
    )
    @pytest.mark.parametrize(
        "op",
        list(WaitConditionOperator),
    )
    def test_wait_remote_event_node(
        self, variable_node: VariableNode, rhs: Any, op: WaitConditionOperator
    ) -> None:
        context = ExecutionContext(str(uuid.uuid4()))
        sender = "local"
        target = "remote"
        w_remote_event_node = WaitRemoteEventNode(
            variable_node=variable_node.qualified_name,
            rhs=rhs,
            op=op,
            remote_id=target,
        )
        w_remote_event_node.set_message_builder(
            FrostMessageBuilder(sender=sender, protocol_version=(1, 0, 0))
        )

        ret = w_remote_event_node.execute(context)
        if isinstance(variable_node, StringVariableNode):
            comparison_result = eval(
                f'"{variable_node.read()}"' + op + f'"{rhs}"'
            )
        else:
            comparison_result = eval(f"{variable_node.read()}" + op + f"{rhs}")

        assert not ret.success
        assert len(ret.messages) == 1
        msg = ret.messages[0]

        assert msg.sender == sender
        assert msg.target == target
        assert msg.header.matches(
            _type=MsgType.REQUEST,
            _namespace=MsgNamespace.VARIABLE,
            _msg_name=VariableMsgName.SUBSCRIBE,
        )
        assert isinstance(msg.payload, VariablePayload)
        assert msg.payload.node == variable_node.qualified_name
        assert msg.payload.value is None

        # create a valid response message
        message_builder = FrostMessageBuilder(
            sender=msg.target, protocol_version=(1, 0, 0)
        )
        response = message_builder.build_variable_update_message(
            target=sender,
            node=variable_node.qualified_name,
            value=variable_node.read(),
            correlation_id=msg.correlation_id,
        )

        is_condition_met = w_remote_event_node.handle_response(
            context, response
        )

        assert is_condition_met == comparison_result
        if is_condition_met:
            ret = w_remote_event_node.execute(context)
            assert ret.success
            assert ret.messages
            assert len(ret.messages) == 1
            assert ret.messages[0].header.matches(
                _type=MsgType.REQUEST,
                _namespace=MsgNamespace.VARIABLE,
                _msg_name=VariableMsgName.UNSUBSCRIBE,
            )
        else:
            ret = w_remote_event_node.execute(context)
            assert not ret.success
            assert len(ret.messages) == 0
