"""Shared helpers for the event interceptor tests.

Used by ``test_events.py`` and ``test_events_segment.py``.
"""

from __future__ import annotations

from unittest import mock

#: A Dapr binding error that proves the event never reached Event Ingress.
_NON_DELIVERY = 'Failed to invoke binding: 500 (dapr errorCode=ERR_INVOKE_OUTPUT_BINDING: Post "https://t/api/eventingress/": EOF)'


def _component(
    tmp_path,
    *,
    name="eventstore",
    type_="bindings.http",
    url="https://tenant.example/api/eventingress/",
):
    meta = (
        f"  - name: url\n    value: {url}\n"
        if url
        else "  - name: rootPath\n    value: /tmp/x\n"
    )
    (tmp_path / f"{name}.yaml").write_text(
        f"apiVersion: dapr.io/v1alpha1\nkind: Component\nmetadata:\n  name: {name}\n"
        f"spec:\n  type: {type_}\n  version: v1\n  metadata:\n{meta}"
    )
    return tmp_path


def _http_client(post_side_effect=None):
    client = mock.AsyncMock()
    client.__aenter__.return_value = client
    response = mock.MagicMock()
    response.raise_for_status = mock.MagicMock()
    client.post = mock.AsyncMock(return_value=response, side_effect=post_side_effect)
    return client
