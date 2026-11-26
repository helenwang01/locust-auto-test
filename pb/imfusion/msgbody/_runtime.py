"""Keep upstream easemob.pb types separate from the existing IM descriptors."""

from google.protobuf import descriptor_pool, message_factory


POOL = descriptor_pool.DescriptorPool()


def _reduce(message):
    return type(message), (), message.__getstate__()


def _set_module(message_type, module_name, symbol_db, prefix=""):
    message_type.__module__ = module_name
    message_type.__qualname__ = prefix + message_type.DESCRIPTOR.name
    # Protobuf's nested-message pickle path otherwise resolves the default pool.
    message_type.__reduce__ = _reduce
    for name, descriptor in message_type.DESCRIPTOR.nested_types_by_name.items():
        nested_type = message_factory.GetMessageClass(descriptor)
        setattr(message_type, name, nested_type)
        _set_module(nested_type, module_name, symbol_db, message_type.__qualname__ + ".")
    symbol_db.RegisterMessage(message_type)


def build_messages(file_descriptor, module_name, namespace):
    # The standard generated-code builder registers in the default symbol
    # database, including its descriptor pool on the pure-Python backend.
    if (
        file_descriptor.enum_types_by_name
        or file_descriptor.extensions_by_name
        or file_descriptor.services_by_name
    ):
        raise ValueError("msgbody isolation supports message-only proto files")
    for name, descriptor in file_descriptor.message_types_by_name.items():
        message_type = message_factory.GetMessageClass(descriptor)
        _set_module(message_type, module_name, namespace["_sym_db"])
        namespace[name] = message_type
