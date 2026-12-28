"""Binding of the results of a method to its declared returns."""

from typing import Any
from unittest.mock import MagicMock

import pytest

from machine_data_model.behavior.control_flow import ControlFlow
from machine_data_model.behavior.execution_context import ExecutionContext
from machine_data_model.behavior.execution_error import ExecutionErrorCode
from machine_data_model.behavior.local_execution_node import CallMethodNode
from machine_data_model.nodes.connectors.abstract_connector import (
    AbstractConnector,
)
from machine_data_model.nodes.connectors.remote_resource import RemoteResource
from machine_data_model.nodes.method_node import AsyncMethodNode
from machine_data_model.nodes.variable_node import NumericalVariableNode


def make_method(
    result: Any, returns: list[str], remote: bool
) -> tuple[AsyncMethodNode, MagicMock]:
    """Build a method and the mock that counts its executions."""
    nodes = [NumericalVariableNode(name=name, value=0) for name in returns]
    if not remote:
        callback = MagicMock(return_value=result)
        return AsyncMethodNode(
            name="begin", returns=list(nodes), callback=callback
        ), callback
    method = AsyncMethodNode(
        name="begin", returns=list(nodes), connector_name="c"
    )
    connector = MagicMock(spec=AbstractConnector)
    connector.call_node_as_method.return_value = result
    method.set_connector(connector)
    method._remote_resource = RemoteResource("ns=1")
    return method, connector.call_node_as_method


@pytest.mark.parametrize("remote", [False, True])
class TestReturns:
    @pytest.mark.parametrize("empty", [None, (), []])
    def test_no_outputs(self, remote: bool, empty: Any) -> None:
        method, calls = make_method(empty, [], remote)

        assert method().return_values == {}
        assert calls.call_count == 1

    @pytest.mark.parametrize(
        ("result", "returns", "expected"),
        [
            (None, ["a"], {"a": None}),
            (7, ["a"], {"a": 7}),
            ([1, 2], ["a", "b"], {"a": 1, "b": 2}),
            ((2, 1), ["a", "b"], {"a": 2, "b": 1}),
        ],
    )
    def test_declared_outputs_keep_their_order(
        self, remote: bool, result: Any, returns: list[str], expected: Any
    ) -> None:
        method, _ = make_method(result, returns, remote)

        assert method().return_values == expected

    @pytest.mark.parametrize(
        ("result", "returns", "received"),
        [
            (True, [], 1),
            ([1], ["a", "b"], 1),
            (None, ["a", "b"], 1),
            # One output of type array is not supported: it reads as three.
            ([1, 2, 3], ["a"], 3),
        ],
    )
    def test_wrong_number_of_results(
        self, remote: bool, result: Any, returns: list[str], received: int
    ) -> None:
        method, calls = make_method(result, returns, remote)

        with pytest.raises(ValueError, match=f"received {received}") as info:
            method()

        assert "'/begin'" in str(info.value)
        assert str(returns) in str(info.value)
        assert calls.call_count == 1

    def test_mapping_is_refused(self, remote: bool) -> None:
        method, _ = make_method({"a": 1}, ["a"], remote)

        with pytest.raises(TypeError, match="mapping"):
            method()

    def test_wrong_result_in_a_flow_does_not_repeat_the_call(
        self, remote: bool
    ) -> None:
        method, calls = make_method(True, [], remote)
        node = CallMethodNode("begin", [], {}, on_unmet="wait")
        node.set_ref_node(method)
        cfg = ControlFlow([node], strict=False)
        context = ExecutionContext("c")

        cfg.execute(context)
        cfg.execute(context)

        assert context.error is not None
        assert context.error.code is ExecutionErrorCode.UNEXPECTED_ERROR
        assert calls.call_count == 1
