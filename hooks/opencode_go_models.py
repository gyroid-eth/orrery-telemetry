"""OpenCode Go's model list and harness admission."""

from . import llm_secret_reader, native_connections, native_server_models

ENDPOINT = native_connections.GO_API_ROOT + '/v1/models'


KEY_MISSING_REASONS = {'credential_unavailable', 'credential_item_missing'}


def read_models(config, *, public_if_key_missing=False, timeout=native_server_models.HTTP_TIMEOUT):
    try:
        key = llm_secret_reader.read_ref(config['credential_ref'])
    except ValueError as error:
        if not public_if_key_missing or str(error) not in KEY_MISSING_REASONS:
            raise
        key = None
    return parse_models(native_server_models.model_payload(
        ENDPOINT, key, user_agent=native_connections.GO_HTTP_USER_AGENT, timeout=timeout))


def _free_chat(row):
    cost = row.get('cost')
    text = cost.get('text') if isinstance(cost, dict) else None
    if not isinstance(text, dict):
        return False
    prices = [text.get(direction) for direction in ('input', 'output')]
    return all(isinstance(price, dict) and type(price.get('price')) in (int, float)
               and price['price'] == 0 for price in prices)


def parse_models(payload):
    rows = payload.get('data') if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError('invalid_model_catalog')
    models = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('invalid_model_catalog')
        identity = native_server_models.model_id(row.get('id'))
        if identity in models:
            raise ValueError('invalid_model_catalog')
        name = row.get('name')
        if (not isinstance(name, str) or not 0 < len(name) <= 256
                or any(ord(char) < 32 or ord(char) == 127 for char in name)):
            name = identity
        limits = row.get('limit')
        limits = limits if isinstance(limits, dict) else {}
        context = limits.get('context')
        if type(context) is not int or not 16 <= context <= 10000000:
            context = None
        output = limits.get('output')
        if type(output) is not int or not 1 <= output <= 10000000:
            output = None
        inputs = row.get('modalities')
        inputs = inputs.get('input') if isinstance(inputs, dict) else None
        inputs = inputs if isinstance(inputs, list) else []
        vision = any(isinstance(value, str) and value.startswith('image/') for value in inputs)
        capabilities = row.get('capabilities')
        tools = capabilities.get('tools') if isinstance(capabilities, dict) else None
        models[identity] = {'id': identity, 'name': name, 'type': row.get('type'),
                            'context': context, 'output': output, 'vision': vision,
                            'free': _free_chat(row),
                            'tools': tools.get('supported') if isinstance(tools, dict) else None,
                            **({'efforts': levels} if (levels := native_server_models.model_efforts(row)) is not None else {})}
    return models


def harness_reason(model, harness):
    # All Go chat models are translated to both protocols. Models with other
    # inference types cannot act as conversational coding agents.
    if model['type'] is None:
        return 'model_metadata_unavailable'
    if model['type'] != 'chat':
        return 'chat_model_required'
    if model['free']:
        return 'opencode_app_required'
    if harness == 'dsh' and model['tools'] is False:
        return 'model_tools_unsupported'
    return None


def require_model(config, identity, harness):
    model = read_models(config, timeout=native_server_models.CHOSEN_HTTP_TIMEOUT).get(identity)
    if model is None:
        raise ValueError('model_not_served')
    reason = harness_reason(model, harness)
    if reason:
        raise ValueError(reason)
    return model
