"""Web app <-> model server contract (lawbot_common.api)."""

import pytest
from pydantic import ValidationError

from lawbot_common import api


def test_error_body_is_openai_shape():
    assert api.error_body('연산 실패', api.SERVER_ERROR) == {
        'error': {'message': '연산 실패', 'type': 'server_error', 'param': None, 'code': None}
    }


def test_requests_reject_unknown_fields_and_types():
    with pytest.raises(ValidationError):
        api.EmbeddingRequest.model_validate({'model': 'e', 'input': ['a'], 'dimensions': 8})
    with pytest.raises(ValidationError):
        api.RerankRequest.model_validate({'model': 'r', 'query': 'q', 'documents': 'a'})  # must be a list


def test_responses_allow_extra_fields():
    # the receiver (web app) accepts extra fields from the server (as with OpenAI responses)
    m = api.ModelsResponse.model_validate({'data': [{'id': 'x', 'type': 'embedding', 'loaded': True, 'new': 1}]})
    assert m.data[0].loaded and m.data[0].model_dump()['new'] == 1
