"""Tests that the generation smoke check sends nothing to a server that is down."""

import httpx
import pytest

from . import test_ms_real_models as smoke


def test_real_generation_smoke_does_not_send_inference_to_down_server(ms_env, tmp_path):
    marker = tmp_path / 'last-use'
    address = 'http://127.0.0.1:9/v1'
    ms_env.setattr(
        smoke,
        'GENERATION_ENV',
        {
            'LAWBOT_LLM_BASE_URL': address,
            'LAWBOT_LLM_API_KEY': 'synthetic-standalone-key',
            'LAWBOT_PRO_MODEL': 'synthetic-model',
            'LAWBOT_MODEL_USE_FILE': str(marker),
            'LAWBOT_MODEL_SERVER_WAIT': '0',
        },
    )
    methods = []

    async def readiness(self, method, url, **kwargs):
        assert marker.is_file()
        methods.append(method)
        raise httpx.ConnectError(f'fake down {url}')

    def inference(*args, **kwargs):
        pytest.fail('sent inference before the server was ready')

    ms_env.setattr(httpx.AsyncClient, 'request', readiness)
    ms_env.setattr(httpx.Client, 'send', inference)
    with pytest.raises(pytest.fail.Exception) as exc:
        smoke.test_chat_answers_in_format()
    assert methods == ['GET']
    assert 'ConnectError' in str(exc.value) and address not in str(exc.value)
