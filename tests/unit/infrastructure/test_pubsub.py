"""Unit tests for MockPubSub."""

from datetime import datetime, timezone

import pytest

from application_sdk.errors.leaves import NonJsonValueError
from application_sdk.infrastructure.pubsub import Message, PubSubError
from application_sdk.testing.mocks import MockPubSub

# MockPubSub.subscribe is deprecated (FND-4892); its delivery behaviour is
# still pinned here until v4.0.0 removes it. The warning itself is asserted
# below and in tests/unit/testing/test_mocks.py.
_IGNORE_SUBSCRIBE_DEPRECATION = pytest.mark.filterwarnings(
    "ignore:MockPubSub.subscribe is deprecated:DeprecationWarning"
)


@_IGNORE_SUBSCRIBE_DEPRECATION
class TestMockPubSub:
    """Tests for MockPubSub."""

    async def test_publish_delivers_to_subscriber(self) -> None:
        """Test that a published message is delivered to a subscriber."""
        pubsub = MockPubSub()
        received: list[Message] = []

        async def handler(msg: Message) -> None:
            received.append(msg)

        await pubsub.subscribe("my-topic", handler)
        await pubsub.publish("my-topic", {"key": "value"})

        assert len(received) == 1
        assert received[0].data == {"key": "value"}
        assert received[0].topic == "my-topic"

    async def test_publish_with_metadata(self) -> None:
        """Test that metadata is included in the delivered message."""
        pubsub = MockPubSub()
        received: list[Message] = []

        async def handler(msg: Message) -> None:
            received.append(msg)

        await pubsub.subscribe("topic", handler)
        await pubsub.publish("topic", {"x": 1}, metadata={"trace": "abc"})

        assert received[0].metadata == {"trace": "abc"}

    async def test_publish_with_no_metadata_defaults_to_empty_dict(self) -> None:
        """Test that metadata defaults to empty dict when not provided."""
        pubsub = MockPubSub()
        received: list[Message] = []

        async def handler(msg: Message) -> None:
            received.append(msg)

        await pubsub.subscribe("topic", handler)
        await pubsub.publish("topic", {"x": 1})

        assert received[0].metadata == {}

    async def test_publish_delivers_to_multiple_subscribers(self) -> None:
        """Test that publishing delivers to all active subscribers."""
        pubsub = MockPubSub()
        received_a: list[Message] = []
        received_b: list[Message] = []

        async def handler_a(msg: Message) -> None:
            received_a.append(msg)

        async def handler_b(msg: Message) -> None:
            received_b.append(msg)

        await pubsub.subscribe("topic", handler_a)
        await pubsub.subscribe("topic", handler_b)
        await pubsub.publish("topic", {"n": 1})

        assert len(received_a) == 1
        assert len(received_b) == 1

    async def test_publish_does_not_deliver_to_other_topics(self) -> None:
        """Test that messages are only delivered to subscribers of the correct topic."""
        pubsub = MockPubSub()
        received: list[Message] = []

        async def handler(msg: Message) -> None:
            received.append(msg)

        await pubsub.subscribe("topic-a", handler)
        await pubsub.publish("topic-b", {"x": 1})

        assert received == []

    async def test_subscribe_returns_active_subscription(self) -> None:
        """Test that subscribe returns a subscription with is_active=True."""
        pubsub = MockPubSub()

        async def handler(msg: Message) -> None:
            pass

        sub = await pubsub.subscribe("topic", handler)

        assert sub.is_active is True
        assert sub.topic == "topic"

    async def test_unsubscribe_deactivates_subscription(self) -> None:
        """Test that unsubscribe deactivates the subscription."""
        pubsub = MockPubSub()

        async def handler(msg: Message) -> None:
            pass

        sub = await pubsub.subscribe("topic", handler)
        await sub.unsubscribe()

        assert sub.is_active is False

    async def test_unsubscribed_handler_does_not_receive_messages(self) -> None:
        """Test that an unsubscribed handler does not receive further messages."""
        pubsub = MockPubSub()
        received: list[Message] = []

        async def handler(msg: Message) -> None:
            received.append(msg)

        sub = await pubsub.subscribe("topic", handler)
        await pubsub.publish("topic", {"first": True})
        await sub.unsubscribe()
        await pubsub.publish("topic", {"second": True})

        assert len(received) == 1
        assert received[0].data == {"first": True}

    async def test_get_published_returns_all_messages(self) -> None:
        """Test that get_published returns all published messages."""
        pubsub = MockPubSub()
        await pubsub.publish("t1", {"a": 1})
        await pubsub.publish("t2", {"b": 2})
        await pubsub.publish("t1", {"c": 3})

        all_msgs = pubsub.get_published()

        assert len(all_msgs) == 3

    async def test_get_published_filtered_by_topic(self) -> None:
        """Test that get_published filters messages by topic."""
        pubsub = MockPubSub()
        await pubsub.publish("t1", {"a": 1})
        await pubsub.publish("t2", {"b": 2})
        await pubsub.publish("t1", {"c": 3})

        t1_msgs = pubsub.get_published(topic="t1")

        assert len(t1_msgs) == 2
        assert all(m.topic == "t1" for m in t1_msgs)

    async def test_get_published_no_topic_filter_returns_copy(self) -> None:
        """Test that get_published returns a copy of the list (not the internal list)."""
        pubsub = MockPubSub()
        await pubsub.publish("t", {"x": 1})

        msgs = pubsub.get_published()
        msgs.clear()

        # Internal list is unchanged
        assert len(pubsub.get_published()) == 1

    async def test_clear_removes_all_state(self) -> None:
        """Test that clear() removes all subscriptions and published messages."""
        pubsub = MockPubSub()
        received: list[Message] = []

        async def handler(msg: Message) -> None:
            received.append(msg)

        await pubsub.subscribe("topic", handler)
        await pubsub.publish("topic", {"x": 1})
        pubsub.clear()

        # After clear, published history is cleared
        assert pubsub.get_published() == []

        # After clear, subscriptions are gone — second message goes unhandled
        await pubsub.publish("topic", {"y": 2})
        # Only the message after clear is in published (clear reset the list)
        assert len(pubsub.get_published()) == 1
        assert pubsub.get_published()[0].data == {"y": 2}
        # Handler was only called for the first message
        assert len(received) == 1

    async def test_published_messages_have_unique_ids(self) -> None:
        """Test that each published message has a unique ID."""
        pubsub = MockPubSub()
        await pubsub.publish("t", {"a": 1})
        await pubsub.publish("t", {"b": 2})

        msgs = pubsub.get_published()
        ids = {m.id for m in msgs}

        assert len(ids) == 2

    async def test_multiple_publishes_accumulate(self) -> None:
        """Test that multiple publishes accumulate in get_published."""
        pubsub = MockPubSub()
        for i in range(5):
            await pubsub.publish("topic", {"i": i})

        assert len(pubsub.get_published()) == 5


class TestPubSubError:
    """Tests for PubSubError."""

    def test_error_code_is_included_in_str(self) -> None:
        """Test that the error code is included in string representation."""
        err = PubSubError("something failed")
        assert "AAF-INF-002" in str(err)

    def test_topic_and_operation_included_in_str(self) -> None:
        """Test that topic and operation are included in string representation."""
        err = PubSubError("failed", topic="my-topic", operation="publish")
        s = str(err)
        assert "topic=my-topic" in s
        assert "operation=publish" in s

    def test_cause_included_in_str(self) -> None:
        """Test that cause is included in string representation."""
        cause = ConnectionError("broker unavailable")
        err = PubSubError("failed", cause=cause)
        assert "ConnectionError" in str(err)


class TestDeprecatedSubscribeSurface:
    """The subscribe half of the PubSub surface is deprecated (FND-4892)."""

    @pytest.mark.parametrize(
        "module",
        [
            "application_sdk.infrastructure.pubsub",
            "application_sdk.infrastructure",
            "application_sdk.infrastructure._dapr.client",
        ],
    )
    def test_message_handler_alias_warns_and_resolves(self, module: str) -> None:
        import importlib

        from application_sdk.infrastructure.pubsub import _MessageHandler

        mod = importlib.import_module(module)
        with pytest.warns(
            DeprecationWarning,
            match=r"MessageHandler is deprecated; use SubscriptionConfig\.handler.*v4\.0\.0",
        ):
            served = mod.MessageHandler
        assert served is _MessageHandler

    def test_subscription_protocol_is_marked(self) -> None:
        from application_sdk.infrastructure.pubsub import Subscription

        assert "v4.0.0" in Subscription.__deprecated__

    def test_protocol_subscribe_is_marked(self) -> None:
        from application_sdk.infrastructure.pubsub import PubSub

        assert "v4.0.0" in PubSub.subscribe.__deprecated__

    def test_unknown_attribute_still_raises(self) -> None:
        import application_sdk.infrastructure.pubsub as pubsub

        with pytest.raises(AttributeError):
            pubsub.NoSuchName  # noqa: B018


async def test_mock_publish_refuses_non_json_value_like_dapr() -> None:
    """The mock applies the Dapr implementation's rule, so an app's unit test
    catches a value production would refuse (FND-5458)."""
    with pytest.raises(NonJsonValueError):
        await MockPubSub().publish(
            "orders", {"t": datetime(2026, 1, 1, tzinfo=timezone.utc)}
        )
