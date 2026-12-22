"""Shared closed-action driver. Hosts own evidence, transactions and reservations."""


def step(request, item, validate, actions, *, key):
    """Bind a model turn to its advertised actions and the host's tool registry."""
    command = validate(item)
    if command is None:
        raise ValueError("无效的模型动作")
    name = command[key]
    if name not in request["brain_schema"]["properties"][key]["enum"] or name not in actions:
        raise ValueError("当前任务未授权该动作")
    return actions[name](command)
