"""Data model builder for creating machine data models from YAML files.

This module provides functionality to build data models, including nodes and
control flows, from YAML configuration files using custom YAML constructors.
"""

from collections.abc import Callable, Hashable
import os
from typing import Any

import yaml

from machine_data_model.behavior.condition import Condition
from machine_data_model.behavior.control_flow import ControlFlow
from machine_data_model.behavior.control_flow_node import ControlFlowNode
from machine_data_model.behavior.if_node import IfNode
from machine_data_model.behavior.local_execution_node import (
    CallMethodNode,
    ReadVariableNode,
    WaitConditionNode,
    WriteVariableNode,
    get_condition_operator,
)
from machine_data_model.behavior.remote_execution_node import (
    CallRemoteMethodNode,
    ReadRemoteVariableNode,
    WaitRemoteEventNode,
    WriteRemoteVariableNode,
)
from machine_data_model.data_model import DataModel
from machine_data_model.nodes.composite_method.composite_method_node import (
    CompositeMethodNode,
)
from machine_data_model.nodes.connectors.mqtt import (
    MqttConnector,
    MqttRemoteResourceSpec,
)
from machine_data_model.nodes.connectors.opcua.opcua_connector import (
    OpcuaConnector,
    OpcuaRemoteResourceSpec,
)
from machine_data_model.nodes.folder_node import FolderNode
from machine_data_model.nodes.measurement_unit.measure_builder import (
    NoneMeasureUnits,
)
from machine_data_model.nodes.method_node import AsyncMethodNode, MethodNode
from machine_data_model.nodes.variable_node import (
    BooleanVariableNode,
    NumericalVariableNode,
    ObjectVariableNode,
    StringVariableNode,
)


def _build_kwargs(
    data: dict[Hashable, Any], default_kwargs: dict[str, Any]
) -> dict[str, Any]:
    """Build kwargs by merging data with default values and validating keys.

    Args:
        data (dict[Hashable, Any]):
            Input data from YAML
        default_kwargs (dict[str, Any]):
            Default values for all allowed keys

    Returns:
        dict[str, Any]:
            Merged kwargs dictionary

    Raises:
        ValueError:
            If unexpected keys are found in data

    """
    unexpected_keys = set(data.keys()) - set(default_kwargs.keys())
    if unexpected_keys:
        raise ValueError(
            f"Unexpected keys: {', '.join(map(str, unexpected_keys))}. "
            f"Allowed keys: {', '.join(default_kwargs.keys())}"
        )

    kwargs = default_kwargs.copy()
    for key, value in data.items():
        kwargs[str(key)] = value
    return kwargs


_CONDITION_KEYS = ("variable", "operator", "rhs")


def _build_condition(item: Any, where: str) -> Condition:
    """Build a condition from a mapping.

    Args:
        item (Any):
            A mapping with exactly the keys `variable`, `operator` and `rhs`.
        where (str):
            The name of the field, for the messages.

    Returns:
        Condition:
            The condition.

    Raises:
        ValueError:
            If the item is not a mapping, a key is unknown or missing, the
            variable is not a string or the operator is not valid.

    """
    if not isinstance(item, dict):
        raise ValueError(
            f"{where} must be a mapping with the keys "
            f"{', '.join(_CONDITION_KEYS)}, got {type(item).__name__}"
        )
    try:
        kwargs = _build_kwargs(item, dict.fromkeys(_CONDITION_KEYS))
        missing = [key for key in _CONDITION_KEYS if key not in item]
        if missing:
            raise ValueError(
                f"Missing keys: {', '.join(missing)}. "
                f"Required keys: {', '.join(_CONDITION_KEYS)}"
            )
        if not isinstance(kwargs["variable"], str):
            raise ValueError("'variable' must be a string")
        return Condition(
            variable=kwargs["variable"],
            operator=get_condition_operator(str(kwargs["operator"])),
            rhs=kwargs["rhs"],
        )
    except ValueError as exp:
        raise ValueError(f"{where}: {exp}") from exp


def _build_requires(value: Any) -> tuple[Condition, ...]:
    """Build the conditions of a `requires` field.

    Args:
        value (Any):
            The value of the field: a list of mappings with exactly the keys
            `variable`, `operator` and `rhs`, or None.

    Returns:
        tuple[Condition, ...]:
            The conditions, in order.

    Raises:
        ValueError:
            If the value is not a list, an item is not a mapping, a key is
            unknown or missing, the variable is not a string or the operator
            is not valid.

    """
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ValueError(
            f"'requires' must be a list of conditions, got "
            f"{type(value).__name__}"
        )
    return tuple(
        _build_condition(item, f"requires[{index}]")
        for index, item in enumerate(value)
    )


def _get_folder(loader: yaml.SafeLoader, node: yaml.MappingNode) -> FolderNode:
    """Construct a folder node from a yaml node.

    Args:
        loader:
            The yaml loader.
        node:
            The yaml node.

    Returns:
        FolderNode:
            The constructed folder node.

    """
    data = loader.construct_mapping(node, deep=True)
    default_kwargs: dict[str, Any] = {
        "id": None,
        "name": "",
        "description": "",
        "children": [],
        "connector_name": None,
        "remote_resource_spec": None,
    }
    kwargs = _build_kwargs(data, default_kwargs)
    kwargs["children"] = {child.name: child for child in kwargs["children"]}

    return FolderNode(**kwargs)


def _get_numerical_variable(
    loader: yaml.SafeLoader, node: yaml.MappingNode
) -> NumericalVariableNode:
    """Construct a numerical variable node from a yaml node.

    Args:
        loader:
            The yaml loader.
        node:
            The yaml node.

    Returns:
        NumericalVariableNode:
            The constructed numerical variable node.

    """
    data = loader.construct_mapping(node)
    default_kwargs = {
        "id": None,
        "name": "",
        "description": "",
        "measure_unit": NoneMeasureUnits.NONE,
        "initial_value": None,
        "default_value": 0,
        "connector_name": None,
        "remote_resource_spec": None,
    }
    kwargs = _build_kwargs(data, default_kwargs)
    kwargs["value"] = (
        kwargs["initial_value"]
        if kwargs["initial_value"] is not None
        and isinstance(kwargs["initial_value"], int | float)
        else kwargs["default_value"]
    )
    del kwargs["initial_value"]
    del kwargs["default_value"]
    return NumericalVariableNode(**kwargs)


def _get_string_variable(
    loader: yaml.SafeLoader, node: yaml.MappingNode
) -> StringVariableNode:
    """Construct a string variable node from a yaml node.

    Args:
        loader:
            The yaml loader.
        node:
            The yaml node.

    Returns:
        StringVariableNode:
            The constructed string variable node.

    """
    data = loader.construct_mapping(node)
    default_kwargs = {
        "id": None,
        "name": "",
        "description": "",
        "initial_value": None,
        "default_value": "",
        "connector_name": None,
        "remote_resource_spec": None,
    }
    kwargs = _build_kwargs(data, default_kwargs)
    kwargs["value"] = (
        kwargs["initial_value"]
        if kwargs["initial_value"] is not None
        and isinstance(kwargs["initial_value"], str)
        else kwargs["default_value"]
    )
    del kwargs["initial_value"]
    del kwargs["default_value"]

    return StringVariableNode(**kwargs)


def _get_boolean_variable(
    loader: yaml.SafeLoader, node: yaml.MappingNode
) -> BooleanVariableNode:
    """Construct a boolean variable node from a yaml node.

    Args:
        loader:
            The yaml loader.
        node:
            The yaml node.

    Returns:
        BooleanVariableNode:
            The constructed boolean variable node.

    """
    data = loader.construct_mapping(node)
    default_kwargs = {
        "id": None,
        "name": "",
        "description": "",
        "initial_value": None,
        "default_value": False,
        "connector_name": None,
        "remote_resource_spec": None,
    }
    kwargs = _build_kwargs(data, default_kwargs)
    kwargs["value"] = (
        kwargs["initial_value"]
        if kwargs["initial_value"] is not None
        and isinstance(kwargs["initial_value"], bool)
        else kwargs["default_value"]
    )
    del kwargs["initial_value"]
    del kwargs["default_value"]
    return BooleanVariableNode(**kwargs)


def _get_object_variable(
    loader: yaml.SafeLoader, node: yaml.MappingNode
) -> ObjectVariableNode:
    """Construct an object variable node from a yaml node.

    Args:
        loader:
            The yaml loader.
        node:
            The yaml node.

    Returns:
        ObjectVariableNode:
            The constructed object variable node.

    """
    data = loader.construct_mapping(node, deep=True)
    default_kwargs: dict[str, Any] = {
        "id": None,
        "name": "",
        "description": "",
        "properties": [],
        "connector_name": None,
        "remote_resource_spec": None,
    }
    kwargs = _build_kwargs(data, default_kwargs)
    kwargs["properties"] = {prop.name: prop for prop in kwargs["properties"]}
    return ObjectVariableNode(**kwargs)


def _get_method_node(
    loader: yaml.SafeLoader,
    node: yaml.MappingNode,
    ctor: Callable[..., MethodNode] = MethodNode,
) -> MethodNode:
    """Construct a method node from a yaml node.

    Args:
        loader:
            The yaml loader.
        node:
            The yaml node.
        ctor:
            The constructor to use for creating the method node.

    Returns:
        MethodNode:
            The constructed method node.

    """
    data = loader.construct_mapping(node, deep=True)
    default_kwargs: dict[str, Any] = {
        "id": None,
        "name": "",
        "description": "",
        "parameters": [],
        "returns": [],
        "connector_name": None,
        "remote_resource_spec": None,
        "requires": [],
    }
    kwargs = _build_kwargs(data, default_kwargs)
    kwargs["requires"] = _build_requires(kwargs["requires"])
    return ctor(**kwargs)


def _get_async_method_node(
    loader: yaml.SafeLoader, node: yaml.MappingNode
) -> MethodNode:
    """Construct an async method node from a yaml node.

    Args:
        loader:
            The yaml loader.
        node:
            The yaml node.

    Returns:
        MethodNode:
            The constructed async method node.

    """
    return _get_method_node(loader, node, AsyncMethodNode)


def _get_read_variable_node(
    loader: yaml.SafeLoader, node: yaml.MappingNode
) -> ControlFlowNode:
    """Construct a read variable node from a yaml node.

    Args:
        loader:
            The yaml loader.
        node:
            The yaml node.

    Returns:
        ControlFlowNode:
            The constructed read variable node.

    """
    data = loader.construct_mapping(node, deep=True)
    default_kwargs = {
        "variable": "",
        "store_as": "",
    }
    kwargs = _build_kwargs(data, default_kwargs)
    return ReadVariableNode(
        variable_node=kwargs["variable"],
        store_as=kwargs["store_as"],
    )


def _get_write_variable_node(
    loader: yaml.SafeLoader, node: yaml.MappingNode
) -> ControlFlowNode:
    """Construct a write variable node from a yaml node.

    Args:
        loader:
            The yaml loader.
        node:
            The yaml node.

    Returns:
        ControlFlowNode:
            The constructed write variable node.

    """
    data = loader.construct_mapping(node, deep=True)
    default_kwargs = {
        "variable": "",
        "value": "",
    }
    kwargs = _build_kwargs(data, default_kwargs)
    return WriteVariableNode(
        variable_node=kwargs["variable"],
        value=kwargs["value"],
    )


def _get_wait_node(
    loader: yaml.SafeLoader, node: yaml.MappingNode
) -> ControlFlowNode:
    """Construct a wait condition node from a yaml node.

    Args:
        loader:
            The yaml loader.
        node:
            The yaml node.

    Returns:
        ControlFlowNode:
            The constructed wait condition node.

    """
    data = loader.construct_mapping(node, deep=True)
    default_kwargs = {
        "variable": "",
        "operator": "",
        "rhs": "",
    }
    kwargs = _build_kwargs(data, default_kwargs)
    return WaitConditionNode(
        variable_node=kwargs["variable"],
        op=get_condition_operator(kwargs["operator"]),
        rhs=kwargs["rhs"],
    )


def _get_if_node(
    loader: yaml.SafeLoader, node: yaml.MappingNode
) -> ControlFlowNode:
    """Construct a decision node from a yaml node.

    Args:
        loader:
            The yaml loader.
        node:
            The yaml node.

    Returns:
        ControlFlowNode:
            The constructed decision node.

    Raises:
        ValueError:
            If the condition or a branch is missing or malformed.

    """
    data = loader.construct_mapping(node, deep=True)
    kwargs = _build_kwargs(data, {"condition": None, "then": None, "else": []})
    for branch in ("then", "else"):
        if not isinstance(kwargs[branch], list):
            raise ValueError(
                f"'{branch}' of an IfNode must be a list of nodes, got "
                f"{type(kwargs[branch]).__name__}"
            )
    return IfNode(
        condition=_build_condition(kwargs["condition"], "condition"),
        then_nodes=kwargs["then"],
        else_nodes=kwargs["else"],
    )


def _get_call_method_node(
    loader: yaml.SafeLoader, node: yaml.MappingNode
) -> ControlFlowNode:
    """Construct a call method node from a yaml node.

    Args:
        loader:
            The yaml loader.
        node:
            The yaml node.

    Returns:
        ControlFlowNode:
            The constructed call method node.

    """
    data = loader.construct_mapping(node, deep=True)
    default_kwargs: dict[str, Any] = {
        "method": "",
        "args": [],
        "kwargs": {},
        "on_unmet": None,
        "timeout": None,
        "store_as": None,
    }
    kwargs = _build_kwargs(data, default_kwargs)
    return CallMethodNode(
        method_node=kwargs["method"],
        args=kwargs["args"],
        kwargs=kwargs["kwargs"],
        on_unmet=kwargs["on_unmet"],
        timeout=kwargs["timeout"],
        store_as=kwargs["store_as"],
    )


def _get_call_remote_method_node(
    loader: yaml.SafeLoader, node: yaml.MappingNode
) -> CallRemoteMethodNode:
    """Construct a call remote method node from a yaml node.

    Args:
        loader:
            The yaml loader.
        node:
            The yaml node.

    Returns:
        CallRemoteMethodNode:
            The constructed call remote method node.

    """
    data = loader.construct_mapping(node, deep=True)
    default_kwargs: dict[str, Any] = {
        "method": "",
        "remote_id": "",
        "args": [],
        "kwargs": {},
        "store_as": None,
    }
    kwargs = _build_kwargs(data, default_kwargs)
    return CallRemoteMethodNode(
        method_node=kwargs["method"],
        remote_id=kwargs["remote_id"],
        args=kwargs["args"],
        kwargs=kwargs["kwargs"],
        store_as=kwargs["store_as"],
    )


def _get_read_remote_variable_node(
    loader: yaml.SafeLoader, node: yaml.MappingNode
) -> ReadRemoteVariableNode:
    """Construct a read remote variable node from a yaml node.

    Args:
        loader:
            The yaml loader.
        node:
            The yaml node.

    Returns:
        ReadRemoteVariableNode:
            The constructed read remote variable node.

    """
    data = loader.construct_mapping(node, deep=True)
    default_kwargs = {
        "variable": "",
        "remote_id": "",
        "store_as": "",
    }
    kwargs = _build_kwargs(data, default_kwargs)
    return ReadRemoteVariableNode(
        variable_node=kwargs["variable"],
        remote_id=kwargs["remote_id"],
        store_as=kwargs["store_as"],
    )


def _get_write_remote_variable_node(
    loader: yaml.SafeLoader, node: yaml.MappingNode
) -> WriteRemoteVariableNode:
    """Construct a write remote variable node from a yaml node.

    Args:
        loader:
            The yaml loader.
        node:
            The yaml node.

    Returns:
        WriteRemoteVariableNode:
            The constructed write remote variable node.

    """
    data = loader.construct_mapping(node, deep=True)
    default_kwargs = {
        "variable": "",
        "remote_id": "",
        "value": "",
    }
    kwargs = _build_kwargs(data, default_kwargs)
    return WriteRemoteVariableNode(
        variable_node=kwargs["variable"],
        remote_id=kwargs["remote_id"],
        value=kwargs["value"],
    )


def _get_wait_remote_event_node(
    loader: yaml.SafeLoader, node: yaml.MappingNode
) -> ControlFlowNode:
    """Construct a wait remote event node from a yaml node.

    Args:
        loader:
            The yaml loader.
        node:
            The yaml node.

    Returns:
        ControlFlowNode:
            The constructed wait remote event node.

    """
    data = loader.construct_mapping(node, deep=True)
    default_kwargs = {
        "variable": "",
        "operator": "",
        "rhs": "",
        "remote_id": "",
    }
    kwargs = _build_kwargs(data, default_kwargs)
    return WaitRemoteEventNode(
        variable_node=kwargs["variable"],
        op=get_condition_operator(kwargs["operator"]),
        rhs=kwargs["rhs"],
        remote_id=kwargs["remote_id"],
    )


def _get_composite_method_node(
    loader: yaml.SafeLoader, node: yaml.MappingNode
) -> MethodNode:
    """Construct a composite method node from a yaml node.

    Args:
        loader:
            The yaml loader.
        node:
            The yaml node.

    Returns:
        MethodNode:
            The constructed composite method node.

    """
    data = loader.construct_mapping(node, deep=True)
    default_kwargs: dict[str, Any] = {
        "id": None,
        "name": "",
        "description": "",
        "parameters": [],
        "returns": [],
        "cfg": [],
        "requires": [],
    }
    kwargs = _build_kwargs(data, default_kwargs)
    kwargs["cfg"] = ControlFlow(kwargs["cfg"])
    kwargs["requires"] = _build_requires(kwargs["requires"])
    return CompositeMethodNode(**kwargs)


def _get_opcua_connector_node(
    loader: yaml.FullLoader, node: yaml.MappingNode
) -> OpcuaConnector:
    """Construct an OPC-UA Connector from a yaml node.

    Args:
        loader:
            The yaml loader.
        node:
            The yaml node.

    Returns:
        OpcuaConnector:
            The constructed OPC-UA Connector.
    """
    data = loader.construct_mapping(node, deep=True)
    default_kwargs = {
        "name": None,
        "ip": "127.0.0.1",
        "ip_env_var": None,
        "port": 4840,
        "port_env_var": None,
        "security_policy": None,
        "host_name": None,
        "client_app_uri": None,
        "certificate_file_path": None,
        "private_key_file_path": None,
        "trust_store_certificates_paths": None,
        "username": None,
        "username_env_var": None,
        "password": None,
        "password_env_var": None,
    }
    kwargs = _build_kwargs(data, default_kwargs)
    return OpcuaConnector(**kwargs)


def _get_opcua_remote_resource_spec(
    loader: yaml.FullLoader, node: yaml.MappingNode
) -> OpcuaRemoteResourceSpec:
    """Construct an object with node settings that are OPC UA specific.

    Args:
        loader:
            The yaml loader.
        node:
            The yaml node.

    Returns:
        OpcuaRemoteResourceSpec:
            The object with the OPC UA node's settings.
    """
    data = loader.construct_mapping(node, deep=True)
    default_kwargs = {
        "remote_path": None,
        "node_id": None,
        "namespace": None,
        "parent_node_id": None,
    }
    kwargs = _build_kwargs(data, default_kwargs)
    return OpcuaRemoteResourceSpec(**kwargs)


def _get_mqtt_connector_node(
    loader: yaml.FullLoader, node: yaml.MappingNode
) -> MqttConnector:
    """Construct an MQTT Connector from a yaml node."""
    data = loader.construct_mapping(node, deep=True)
    default_kwargs = {
        "name": None,
        "ip": "127.0.0.1",
        "ip_env_var": None,
        "port": 1883,
        "port_env_var": None,
        "username": None,
        "username_env_var": None,
        "password": None,
        "password_env_var": None,
        "client_id": None,
        "topic_prefix": None,
        "keepalive": 60,
        "qos": 0,
        "retain": False,
        "payload_codec": "string",
    }
    kwargs = _build_kwargs(data, default_kwargs)
    return MqttConnector(**kwargs)


def _get_mqtt_remote_resource_spec(
    loader: yaml.FullLoader, node: yaml.MappingNode
) -> MqttRemoteResourceSpec:
    """Construct an MQTT remote resource spec from a yaml node."""
    data = loader.construct_mapping(node, deep=True)
    default_kwargs = {
        "remote_path": None,
        "topic": None,
        "topic_prefix": None,
        "publish_topic": None,
        "subscribe_topic": None,
        "qos": None,
        "retain": None,
    }
    kwargs = _build_kwargs(data, default_kwargs)
    return MqttRemoteResourceSpec(**kwargs)


def _register_yaml_constructors() -> None:
    """Register all YAML constructors for data model building."""
    constructors = {
        FolderNode: _get_folder,
        NumericalVariableNode: _get_numerical_variable,
        StringVariableNode: _get_string_variable,
        BooleanVariableNode: _get_boolean_variable,
        ObjectVariableNode: _get_object_variable,
        MethodNode: _get_method_node,
        AsyncMethodNode: _get_async_method_node,
        CompositeMethodNode: _get_composite_method_node,
        ReadVariableNode: _get_read_variable_node,
        WriteVariableNode: _get_write_variable_node,
        WaitConditionNode: _get_wait_node,
        IfNode: _get_if_node,
        CallMethodNode: _get_call_method_node,
        CallRemoteMethodNode: _get_call_remote_method_node,
        ReadRemoteVariableNode: _get_read_remote_variable_node,
        WriteRemoteVariableNode: _get_write_remote_variable_node,
        WaitRemoteEventNode: _get_wait_remote_event_node,
        OpcuaConnector: _get_opcua_connector_node,
        OpcuaRemoteResourceSpec: _get_opcua_remote_resource_spec,
        MqttConnector: _get_mqtt_connector_node,
        MqttRemoteResourceSpec: _get_mqtt_remote_resource_spec,
    }

    for node, constructor in constructors.items():
        tag = node.__name__
        module = node.__module__
        yaml.SafeLoader.add_constructor(f"tag:yaml.org,2002:{tag}", constructor)
        yaml.SafeLoader.add_constructor(
            f"tag:yaml.org,2002:python/object:{module}.{tag}", constructor
        )


_register_yaml_constructors()


class DataModelBuilder:
    """A class to build a data model from a yaml file.

    Attributes:
        cache (dict[str, DataModel]):
            A cache mapping file paths to loaded DataModel instances.

    """

    cache: dict[str, DataModel]

    def __init__(self, strict_requires: bool = False) -> None:
        """Initialize a new DataModelBuilder instance.

        Args:
            strict_requires (bool):
                If True, building a data model fails when a call node calls a
                method with `requires` without setting `on_unmet`; otherwise
                that only logs a warning. It is an argument of the builder,
                not a key of the YAML file.

        """
        self.cache = {}
        self.strict_requires = strict_requires

    def _create_data_model(self, data: Any) -> DataModel:
        """Create the data model from the loaded YAML mapping.

        Args:
            data (Any):
                The mapping read from the YAML file or string.

        Returns:
            DataModel:
                The data model.

        Raises:
            ValueError:
                If the file sets `strict_requires` itself.

        """
        if isinstance(data, dict) and "strict_requires" in data:
            raise ValueError(
                "'strict_requires' is not a key of the data model file: set "
                "it on the DataModelBuilder"
            )
        return DataModel(**data, strict_requires=self.strict_requires)

    def from_string(self, data_model_string: str) -> DataModel:
        """Create a data model from a YAML string.

        Args:
            data_model_string:
                The YAML string containing the data model.

        Returns:
            DataModel:
                The data model.

        """
        # Load the YAML string
        data = yaml.load(data_model_string, Loader=yaml.SafeLoader)

        # Create the data model
        return self._create_data_model(data)

    def _load_data_model(self, data_model_path: str) -> DataModel:
        """Create a data model from a yaml file.

        Args:
            data_model_path:
                The path to the yaml file containing the data model.

        Returns:
            DataModel:
                The data model.

        """
        with open(data_model_path) as file:
            data = yaml.load(file, Loader=yaml.SafeLoader)

        return self._create_data_model(data)

    def get_data_model(self, data_model_path: str) -> DataModel:
        """Get a data model from a yaml file.

        Args:
            data_model_path:
                The path to the yaml file containing the data model.

        Returns:
            DataModel:
                The data model created from the yaml file.

        """
        full_path = os.path.abspath(data_model_path)

        if full_path not in self.cache:
            data_model = self._load_data_model(full_path)
            self.cache[full_path] = data_model

        return self.cache[full_path]
