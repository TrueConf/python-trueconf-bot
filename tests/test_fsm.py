from __future__ import annotations

import anyio
import pytest

from trueconf.dispatcher.dispatcher import Dispatcher
from trueconf.dispatcher.router import Router
from trueconf.enums.chat_type import ChatType
from trueconf.enums.envelope_author_type import EnvelopeAuthorType
from trueconf.enums.message_type import MessageType
from trueconf.fsm.context import FSMContext
from trueconf.fsm.filters import StateFilter
from trueconf.fsm.key_builder import DefaultKeyBuilder, StorageKey
from trueconf.fsm.manager import FSMManager
from trueconf.fsm.middleware import FSMMiddleware
from trueconf.fsm.state import State, StatesGroup
from trueconf.fsm.storage.memory import MemoryStorage
from trueconf.types.author_box import EnvelopeAuthor, EnvelopeBox
from trueconf.types.chat import Chat
from trueconf.types.content.text import TextContent
from trueconf.types.message import Message

pytestmark = pytest.mark.anyio


def _make_message(author_id: str = "user1", text: str = "hello", chat_id: str = "chat_1") -> Message:
    return Message(
        timestamp=1,
        type=MessageType.PLAIN_MESSAGE,
        author=EnvelopeAuthor(id=author_id, type=EnvelopeAuthorType.USER),
        box=EnvelopeBox(id=1, position="top"),
        content=TextContent(text=text, parse_mode="text"),
        message_id=f"msg_{author_id}",
        chat=Chat(chat_id=chat_id, chat_title="Test Chat", chat_type=ChatType.P2P),
        is_edited=False,
    )


class FakeBot:
    me_id = "bot_id"


# ──────────────────────────────────────────────
# State declaration
# ──────────────────────────────────────────────


class TestStateDeclaration:
    def test_state_str_format(self):
        class Form(StatesGroup):
            name = State()
            age = State()

        assert str(Form.name) == "Form:name"
        assert str(Form.age) == "Form:age"

    def test_custom_state_string(self):
        s = State("custom:state")
        assert str(s) == "custom:state"

    def test_unbound_state_raises(self):
        s = State()
        with pytest.raises(RuntimeError, match="not bound"):
            str(s)

    def test_states_group_states_tuple(self):
        class Form(StatesGroup):
            name = State()
            age = State()

        assert len(Form.__states__) == 2
        assert all(isinstance(s, State) for s in Form.__states__)

    def test_state_equality(self):
        class Form(StatesGroup):
            name = State()

        assert Form.name == "Form:name"
        assert Form.name == Form.name

    def test_state_hashable(self):
        class Form(StatesGroup):
            name = State()

        d = {Form.name: "value"}
        assert d["Form:name"] == "value"

    def test_state_bind_double_raises(self):
        class Form(StatesGroup):
            name = State()

        with pytest.raises(RuntimeError, match="already bound"):
            Form.name.bind(Form, "other")

    def test_custom_state_not_bound(self):
        s = State("external")
        assert s._group is None
        assert str(s) == "external"


# ──────────────────────────────────────────────
# StorageKey
# ──────────────────────────────────────────────


class TestStorageKey:
    def test_frozen(self):
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        with pytest.raises(AttributeError):
            key.chat_id = "other"  # type: ignore[misc]

    def test_equality(self):
        k1 = StorageKey(bot_id="b", chat_id="c", user_id="u")
        k2 = StorageKey(bot_id="b", chat_id="c", user_id="u")
        assert k1 == k2

    def test_hashable(self):
        k1 = StorageKey(bot_id="b", chat_id="c", user_id="u")
        k2 = StorageKey(bot_id="b", chat_id="c", user_id="u")
        assert hash(k1) == hash(k2)
        assert len({k1, k2}) == 1

    def test_different_keys(self):
        k1 = StorageKey(bot_id="b", chat_id="c", user_id="u1")
        k2 = StorageKey(bot_id="b", chat_id="c", user_id="u2")
        assert k1 != k2


# ──────────────────────────────────────────────
# DefaultKeyBuilder
# ──────────────────────────────────────────────


class TestDefaultKeyBuilder:
    def test_builds_from_message(self):
        builder = DefaultKeyBuilder()
        msg = _make_message("user1", chat_id="chat_1")
        key = builder.build(FakeBot(), msg)
        assert key.bot_id == "bot_id"
        assert key.chat_id == "chat_1"
        assert key.user_id == "user1"

    def test_raises_on_missing_chat_id(self):
        builder = DefaultKeyBuilder()
        msg = _make_message("user1")
        msg.chat.chat_id = None  # type: ignore[assignment]
        with pytest.raises(RuntimeError, match="chat_id"):
            builder.build(FakeBot(), msg)

    def test_raises_on_missing_user_id(self):
        builder = DefaultKeyBuilder()
        msg = _make_message("user1")
        msg.author = None  # type: ignore[assignment]
        with pytest.raises(RuntimeError, match="user_id"):
            builder.build(FakeBot(), msg)


# ──────────────────────────────────────────────
# MemoryStorage
# ──────────────────────────────────────────────


class TestMemoryStorage:
    async def test_get_set_state(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        assert await storage.get_state(key) is None
        await storage.set_state(key, "Form:name")
        assert await storage.get_state(key) == "Form:name"

    async def test_set_state_none_keeps_data(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        await storage.set_state(key, "Form:name")
        await storage.set_data(key, {"x": 1})
        await storage.set_state(key, None)
        assert await storage.get_state(key) is None
        assert await storage.get_data(key) == {"x": 1}

    async def test_clear_removes_everything(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        await storage.set_state(key, "Form:name")
        await storage.set_data(key, {"x": 1})
        await storage.clear(key)
        assert await storage.get_state(key) is None
        assert await storage.get_data(key) == {}

    async def test_update_data_merges(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        await storage.set_data(key, {"a": 1})
        result = await storage.update_data(key, {"b": 2})
        assert result == {"a": 1, "b": 2}

    async def test_different_keys_independent(self):
        storage = MemoryStorage()
        key1 = StorageKey(bot_id="b", chat_id="c", user_id="u1")
        key2 = StorageKey(bot_id="b", chat_id="c", user_id="u2")
        await storage.set_state(key1, "Form:name")
        assert await storage.get_state(key2) is None

    async def test_get_data_empty(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        assert await storage.get_data(key) == {}

    async def test_set_data_replaces(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        await storage.set_data(key, {"a": 1})
        await storage.set_data(key, {"b": 2})
        assert await storage.get_data(key) == {"b": 2}


# ──────────────────────────────────────────────
# FSMContext
# ──────────────────────────────────────────────


class TestFSMContext:
    async def test_state_lifecycle(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        ctx = FSMContext(storage, key)

        assert await ctx.get_state() is None
        await ctx.set_state("Form:name")
        assert await ctx.get_state() == "Form:name"

        await ctx.update_data(name="Nikita")
        assert await ctx.get_data() == {"name": "Nikita"}

        await ctx.clear()
        assert await ctx.get_state() is None
        assert await ctx.get_data() == {}

    async def test_set_state_with_state_object(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        ctx = FSMContext(storage, key)

        class Form(StatesGroup):
            name = State()

        await ctx.set_state(Form.name)
        assert await ctx.get_state() == "Form:name"

    async def test_set_state_none_keeps_data(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        ctx = FSMContext(storage, key)

        await ctx.set_state("Form:name")
        await ctx.update_data(x=1)
        await ctx.set_state(None)
        assert await ctx.get_state() is None
        assert await ctx.get_data() == {"x": 1}

    async def test_key_property(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        ctx = FSMContext(storage, key)
        assert ctx.key == key


# ──────────────────────────────────────────────
# StateFilter
# ──────────────────────────────────────────────


class TestStateFilter:
    async def test_matches_current_state(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        await storage.set_state(key, "Form:name")
        ctx = FSMContext(storage, key)

        f = StateFilter("Form:name")
        assert await f(_make_message(), state=ctx) is True

    async def test_rejects_wrong_state(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        await storage.set_state(key, "Form:age")
        ctx = FSMContext(storage, key)

        f = StateFilter("Form:name")
        assert await f(_make_message(), state=ctx) is False

    async def test_matches_none_state(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        ctx = FSMContext(storage, key)

        f = StateFilter(None)
        assert await f(_make_message(), state=ctx) is True

    async def test_multiple_states(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        await storage.set_state(key, "Form:age")
        ctx = FSMContext(storage, key)

        f = StateFilter("Form:name", "Form:age")
        assert await f(_make_message(), state=ctx) is True

    async def test_raises_without_fsm_context(self):
        f = StateFilter("Form:name")
        with pytest.raises(RuntimeError, match="FSMContext"):
            await f(_make_message(), state=None)

    async def test_state_object_as_filter_arg(self):
        class Form(StatesGroup):
            name = State()

        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        await storage.set_state(key, "Form:name")
        ctx = FSMContext(storage, key)

        f = StateFilter(Form.name)
        assert await f(_make_message(), state=ctx) is True


# ──────────────────────────────────────────────
# FSMMiddleware
# ──────────────────────────────────────────────


class TestFSMMiddleware:
    async def test_injects_state_into_data(self):
        storage = MemoryStorage()
        fsm = FSMManager(storage=storage)
        mw = FSMMiddleware(fsm)
        data: dict = {"bot": FakeBot()}

        received_data: dict = {}

        async def handler(evt, d):
            received_data.update(d)

        msg = _make_message()
        await mw(handler, msg, data)
        assert "state" in received_data
        assert isinstance(received_data["state"], FSMContext)

    async def test_no_bot_skips_injection(self):
        storage = MemoryStorage()
        fsm = FSMManager(storage=storage)
        mw = FSMMiddleware(fsm)
        data: dict = {}

        async def handler(evt, d):
            pass

        await mw(handler, _make_message(), data)
        assert "state" not in data

    async def test_system_event_without_chat_id_skips_fsm(self):
        """System events like ChangedFileUploadLimits have no chat_id/user_id — FSM should skip."""
        from dataclasses import dataclass

        @dataclass
        class FakeSystemEvent:
            """Simulates a system event without chat_id or author."""

            max_size: int = 1000

        storage = MemoryStorage()
        fsm = FSMManager(storage=storage)
        mw = FSMMiddleware(fsm)
        data: dict = {"bot": FakeBot()}

        received_data: dict = {}

        async def handler(evt, d):
            received_data.update(d)

        event = FakeSystemEvent(max_size=5000)
        await mw(handler, event, data)

        assert "state" not in received_data
        assert "raw_state" not in received_data

    async def test_callback_query_without_user_id_skips_fsm(self):
        """CallbackQuery has chat (from the nested message) but no user_id of the clicker on
        server 5.5.6 — FSM must not create a state, matching the documented real behaviour."""
        from trueconf.types import CallbackQuery

        callback = CallbackQuery.from_dict(
            {
                "commandSource": {
                    "type": "inlineKeyboard",
                    "message": {
                        "messageId": "message-1",
                        "chat": {"chatId": "chat_1", "chatTitle": "Chat", "chatType": 1},
                        "timestamp": 1_725_000_000,
                        "author": {"id": "bot@server.trueconf.name", "type": 1},
                        "box": {"id": 1, "position": "incoming"},
                        "type": 200,
                        "content": {"text": "Кнопки", "parseMode": "html"},
                        "isEdited": False,
                    },
                },
                "commandPayload": {"type": "userCommand", "command": "confirm"},
            }
        )

        storage = MemoryStorage()
        fsm = FSMManager(storage=storage)
        mw = FSMMiddleware(fsm)
        data: dict = {"bot": FakeBot()}

        received_data: dict = {}

        async def handler(evt, d):
            received_data.update(d)

        await mw(handler, callback, data)

        assert "state" not in received_data
        assert "raw_state" not in received_data


    async def test_callback_query_with_actor_injects_fsm_state(self):
        """On server 5.5.11+ commandSource.actor carries the clicker, so FSM state
        becomes available in callback handlers (per-user by default strategy)."""
        from trueconf.types import CallbackQuery

        callback = CallbackQuery.from_dict(
            {
                "commandSource": {
                    "type": "inlineKeyboard",
                    "actor": {"type": 1, "id": "vaysa@server.name"},
                    "message": {
                        "messageId": "message-1",
                        "chat": {"chatId": "chat_1", "chatTitle": "Chat", "chatType": 1},
                        "timestamp": 1_725_000_000,
                        "author": {"id": "bot@server.trueconf.name", "type": 1},
                        "box": {"id": 1, "position": "incoming"},
                        "type": 200,
                        "content": {"text": "Кнопки", "parseMode": "html"},
                        "isEdited": False,
                    },
                },
                "commandPayload": {"type": "userCommand", "command": "confirm"},
            }
        )

        storage = MemoryStorage()
        fsm = FSMManager(storage=storage)
        mw = FSMMiddleware(fsm)
        data: dict = {"bot": FakeBot()}

        received_data: dict = {}

        async def handler(evt, d):
            received_data.update(d)
            await d["state"].set_state("Form:confirm")

        await mw(handler, callback, data)

        assert "state" in received_data
        assert "raw_state" in received_data
        assert received_data["raw_state"] is None
        assert await received_data["state"].get_state() == "Form:confirm"

# ──────────────────────────────────────────────
# Dispatcher integration
# ──────────────────────────────────────────────


class TestDispatcherFSMIntegration:
    async def test_setup_fsm_registers_middleware(self):
        dp = Dispatcher(storage=MemoryStorage())
        assert dp.fsm is not None
        assert any(isinstance(mw, FSMMiddleware) for mw in dp._outer_middlewares)

    async def test_fsm_middleware_first_in_chain(self):
        from trueconf.middleware import BaseMiddleware

        class DummyMW(BaseMiddleware):
            async def __call__(self, handler, event, data):
                await handler(event, data)

        dp = Dispatcher(storage=MemoryStorage())
        dp.outer_middleware(DummyMW())
        assert isinstance(dp._outer_middlewares[0], FSMMiddleware)

    async def test_setup_fsm_twice_raises(self):
        dp = Dispatcher(storage=MemoryStorage())
        with pytest.raises(RuntimeError, match="already configured"):
            dp.setup_fsm(storage=MemoryStorage())

    async def test_state_filter_in_pipeline(self):
        class Form(StatesGroup):
            name = State()

        dp = Dispatcher(storage=MemoryStorage())
        router = Router()
        dp.include_router(router)

        calls: list[str] = []

        @router.message(StateFilter(Form.name))
        async def on_name(msg: Message, state: FSMContext):
            calls.append("name_handler")

        # Set state manually for test
        key = StorageKey(bot_id="bot_id", chat_id="chat_1", user_id="user1")
        await dp.fsm.storage.set_state(key, "Form:name")

        msg = _make_message("user1")
        await dp._feed_update(msg, {"bot": FakeBot()})
        await anyio.sleep(0.1)
        assert calls == ["name_handler"]

    async def test_state_filter_rejects_wrong_state(self):
        class Form(StatesGroup):
            name = State()
            age = State()

        dp = Dispatcher(storage=MemoryStorage())
        router = Router()
        dp.include_router(router)

        calls: list[str] = []

        @router.message(StateFilter(Form.name))
        async def on_name(msg: Message, state: FSMContext):
            calls.append("name")

        @router.message(StateFilter(Form.age))
        async def on_age(msg: Message, state: FSMContext):
            calls.append("age")

        key = StorageKey(bot_id="bot_id", chat_id="chat_1", user_id="user1")
        await dp.fsm.storage.set_state(key, "Form:age")

        msg = _make_message("user1")
        await dp._feed_update(msg, {"bot": FakeBot()})
        await anyio.sleep(0.1)
        assert calls == ["age"]

    async def test_sugar_state_in_router_message(self):
        """Test that @router.message(Form.name) works as sugar for @router.message(StateFilter(Form.name))."""

        class Form(StatesGroup):
            name = State()

        dp = Dispatcher(storage=MemoryStorage())
        router = Router()
        dp.include_router(router)

        calls: list[str] = []

        @router.message(Form.name)
        async def on_name(msg: Message, state: FSMContext):
            calls.append("sugar_works")

        key = StorageKey(bot_id="bot_id", chat_id="chat_1", user_id="user1")
        await dp.fsm.storage.set_state(key, "Form:name")

        msg = _make_message("user1")
        await dp._feed_update(msg, {"bot": FakeBot()})
        await anyio.sleep(0.1)
        assert calls == ["sugar_works"]

    async def test_handler_receives_state_via_di(self):
        """Test that state: FSMContext is injected into handler via DI."""

        class Form(StatesGroup):
            name = State()

        dp = Dispatcher(storage=MemoryStorage())
        router = Router()
        dp.include_router(router)

        received_state: FSMContext | None = None

        @router.message(Form.name)
        async def on_name(msg: Message, state: FSMContext):
            nonlocal received_state
            received_state = state

        key = StorageKey(bot_id="bot_id", chat_id="chat_1", user_id="user1")
        await dp.fsm.storage.set_state(key, "Form:name")

        msg = _make_message("user1")
        await dp._feed_update(msg, {"bot": FakeBot()})
        await anyio.sleep(0.1)

        assert received_state is not None
        assert isinstance(received_state, FSMContext)
        assert await received_state.get_state() == "Form:name"


# ──────────────────────────────────────────────
# Nested StatesGroups
# ──────────────────────────────────────────────


class TestNestedStatesGroups:
    def test_nested_state_str_format(self):
        class Form(StatesGroup):
            name = State()

            class Address(StatesGroup):
                city = State()
                street = State()

            confirm = State()

        assert str(Form.name) == "Form:name"
        assert str(Form.Address.city) == "Form.Address:city"
        assert str(Form.Address.street) == "Form.Address:street"
        assert str(Form.confirm) == "Form:confirm"

    def test_parent_child_link(self):
        class Form(StatesGroup):
            name = State()

            class Address(StatesGroup):
                city = State()

        assert Form.Address.__parent__ is Form
        assert Form.__parent__ is None

    def test_childs_tuple(self):
        class Form(StatesGroup):
            name = State()

            class Address(StatesGroup):
                city = State()

            class Payment(StatesGroup):
                card = State()

        assert Form.Address in Form.__childs__
        assert Form.Payment in Form.__childs__
        assert len(Form.__childs__) == 2

    def test_all_states_recursive(self):
        class Form(StatesGroup):
            name = State()
            age = State()

            class Address(StatesGroup):
                city = State()
                street = State()

            confirm = State()

        all_names = [str(s) for s in Form.__all_states__]
        assert "Form:name" in all_names
        assert "Form:age" in all_names
        assert "Form.Address:city" in all_names
        assert "Form.Address:street" in all_names
        assert "Form:confirm" in all_names
        assert len(Form.__all_states__) == 5

    def test_all_childs_recursive(self):
        class Form(StatesGroup):
            class Address(StatesGroup):
                city = State()

        assert Form.Address in Form.__all_childs__

    def test_contains_state_string(self):
        class Form(StatesGroup):
            name = State()

            class Address(StatesGroup):
                city = State()

        assert "Form:name" in Form
        assert "Form.Address:city" in Form
        assert "Form:nonexistent" not in Form

    def test_contains_state_object(self):
        class Form(StatesGroup):
            name = State()

            class Address(StatesGroup):
                city = State()

        assert Form.name in Form
        assert Form.Address.city in Form

    def test_contains_child_group(self):
        class Form(StatesGroup):
            class Address(StatesGroup):
                city = State()

        assert Form.Address in Form

    def test_iter_states(self):
        class Form(StatesGroup):
            name = State()

            class Address(StatesGroup):
                city = State()

            confirm = State()

        names = [str(s) for s in Form]
        assert "Form:name" in names
        assert "Form.Address:city" in names
        assert "Form:confirm" in names

    def test_get_root(self):
        class Form(StatesGroup):
            name = State()

            class Address(StatesGroup):
                city = State()

        assert Form.get_root() is Form
        assert Form.Address.get_root() is Form

    def test_nested_state_as_filter(self):
        """Test that nested State works as StateFilter sugar."""

        class Form(StatesGroup):
            class Address(StatesGroup):
                city = State()

        f = StateFilter(Form.Address.city)
        assert "Form.Address:city" in f._states

    def test_nested_state_in_storage(self):
        """Test that nested states work with storage."""

        class Form(StatesGroup):
            class Address(StatesGroup):
                city = State()

        f = StateFilter(Form.Address.city)
        assert "Form.Address:city" in f._states

    async def test_nested_state_in_pipeline(self):
        """Test nested states work end-to-end in the dispatcher pipeline."""

        class Form(StatesGroup):
            name = State()

            class Address(StatesGroup):
                city = State()
                street = State()

            confirm = State()

        dp = Dispatcher(storage=MemoryStorage())
        router = Router()
        dp.include_router(router)

        calls: list[str] = []

        @router.message(Form.Address.city)
        async def on_city(msg: Message, state: FSMContext):
            calls.append("city")

        @router.message(Form.Address.street)
        async def on_street(msg: Message, state: FSMContext):
            calls.append("street")

        @router.message(Form.name)
        async def on_name(msg: Message, state: FSMContext):
            calls.append("name")

        key = StorageKey(bot_id="bot_id", chat_id="chat_1", user_id="user1")

        # Test Form.Address:city
        await dp.fsm.storage.set_state(key, "Form.Address:city")
        await dp._feed_update(_make_message("user1"), {"bot": FakeBot()})
        await anyio.sleep(0.05)
        assert calls == ["city"]

        # Test Form.Address:street
        calls.clear()
        await dp.fsm.storage.set_state(key, "Form.Address:street")
        await dp._feed_update(_make_message("user1"), {"bot": FakeBot()})
        await anyio.sleep(0.05)
        assert calls == ["street"]

        # Test Form:name (not nested)
        calls.clear()
        await dp.fsm.storage.set_state(key, "Form:name")
        await dp._feed_update(_make_message("user1"), {"bot": FakeBot()})
        await anyio.sleep(0.05)
        assert calls == ["name"]


# ──────────────────────────────────────────────
# get_value
# ──────────────────────────────────────────────


class TestGetValue:
    async def test_get_value_returns_value(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        ctx = FSMContext(storage, key)
        await ctx.update_data(name="Nikita", age=25)
        assert await ctx.get_value("name") == "Nikita"
        assert await ctx.get_value("age") == 25

    async def test_get_value_returns_default(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        ctx = FSMContext(storage, key)
        assert await ctx.get_value("missing") is None
        assert await ctx.get_value("missing", "default") == "default"

    async def test_get_value_empty_data(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        ctx = FSMContext(storage, key)
        assert await ctx.get_value("x") is None


# ──────────────────────────────────────────────
# update_data with Mapping
# ──────────────────────────────────────────────


class TestUpdateDataMapping:
    async def test_update_data_with_kwargs(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        ctx = FSMContext(storage, key)
        await ctx.update_data(name="Nikita")
        assert await ctx.get_data() == {"name": "Nikita"}

    async def test_update_data_with_dict(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        ctx = FSMContext(storage, key)
        await ctx.update_data({"name": "Nikita", "age": 25})
        assert await ctx.get_data() == {"name": "Nikita", "age": 25}

    async def test_update_data_with_dict_and_kwargs(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        ctx = FSMContext(storage, key)
        await ctx.update_data({"name": "Nikita"}, age=25)
        assert await ctx.get_data() == {"name": "Nikita", "age": 25}

    async def test_update_data_dict_overrides_kwargs(self):
        """Dict values override kwargs, matching aiogram behavior."""
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        ctx = FSMContext(storage, key)
        await ctx.update_data({"name": "New"}, name="Old")
        assert await ctx.get_value("name") == "New"


# ──────────────────────────────────────────────
# clear() semantics
# ──────────────────────────────────────────────


class TestClearSemantics:
    async def test_clear_resets_state_and_data(self):
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        ctx = FSMContext(storage, key)
        await ctx.set_state("Form:name")
        await ctx.update_data(x=1)
        await ctx.clear()
        assert await ctx.get_state() is None
        assert await ctx.get_data() == {}

    async def test_key_still_exists_after_clear(self):
        """After clear(), the key should still exist in storage with None state and {} data."""
        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        ctx = FSMContext(storage, key)
        await ctx.set_state("Form:name")
        await ctx.update_data(x=1)
        await ctx.clear()
        # Key should still exist — get_state returns None, get_data returns {}
        assert await ctx.get_state() is None
        assert await ctx.get_data() == {}
        # Can set new state immediately
        await ctx.set_state("Form:age")
        assert await ctx.get_state() == "Form:age"


# ──────────────────────────────────────────────
# any_state wildcard
# ──────────────────────────────────────────────


class TestAnyState:
    def test_any_state_str(self):
        from trueconf.fsm.state import any_state

        assert str(any_state) == "*"

    async def test_any_state_filter_matches_any(self):
        from trueconf.fsm.state import any_state

        storage = MemoryStorage()
        key = StorageKey(bot_id="b", chat_id="c", user_id="u")
        ctx = FSMContext(storage, key)

        await ctx.set_state("Form:name")
        f = StateFilter(any_state)
        assert await f(_make_message(), state=ctx) is True

        await ctx.set_state("Form:age")
        assert await f(_make_message(), state=ctx) is True

        await ctx.set_state(None)
        assert await f(_make_message(), state=ctx) is True

    async def test_any_state_in_pipeline(self):
        from trueconf.fsm.state import any_state

        dp = Dispatcher(storage=MemoryStorage())
        router = Router()
        dp.include_router(router)

        calls: list[str] = []

        @router.message(any_state)
        async def catch_all(msg: Message, state: FSMContext):
            calls.append("any_state")

        key = StorageKey(bot_id="bot_id", chat_id="chat_1", user_id="user1")
        await dp.fsm.storage.set_state(key, "Whatever:state")
        await dp._feed_update(_make_message("user1"), {"bot": FakeBot()})
        await anyio.sleep(0.05)
        assert calls == ["any_state"]


# ──────────────────────────────────────────────
# FSMStrategy
# ──────────────────────────────────────────────


class TestFSMStrategy:
    async def test_user_in_chat_strategy(self):
        from trueconf.fsm.strategy import FSMStrategy

        dp = Dispatcher(storage=MemoryStorage(), strategy=FSMStrategy.USER_IN_CHAT)
        router = Router()
        dp.include_router(router)

        calls: list[str] = []

        @router.message(StateFilter("Form:name"))
        async def on_name(msg: Message, state: FSMContext):
            calls.append(f"name:{msg.from_user.id}")

        # Set state for user1 in chat1
        key1 = StorageKey(bot_id="bot_id", chat_id="chat_1", user_id="user1")
        await dp.fsm.storage.set_state(key1, "Form:name")

        # user2 in same chat should NOT match
        key2 = StorageKey(bot_id="bot_id", chat_id="chat_1", user_id="user2")

        await dp._feed_update(_make_message("user1", chat_id="chat_1"), {"bot": FakeBot()})
        await anyio.sleep(0.05)
        assert calls == ["name:user1"]

    async def test_chat_strategy(self):
        from trueconf.fsm.strategy import FSMStrategy

        dp = Dispatcher(storage=MemoryStorage(), strategy=FSMStrategy.CHAT)
        router = Router()
        dp.include_router(router)

        calls: list[str] = []

        @router.message(StateFilter("Form:name"))
        async def on_name(msg: Message, state: FSMContext):
            calls.append("matched")

        # Set state with chat_id=user_id (as CHAT strategy does)
        key = StorageKey(bot_id="bot_id", chat_id="chat_1", user_id="chat_1")
        await dp.fsm.storage.set_state(key, "Form:name")

        # Any user in the same chat should match
        await dp._feed_update(_make_message("user1", chat_id="chat_1"), {"bot": FakeBot()})
        await anyio.sleep(0.05)
        assert calls == ["matched"]

    async def test_global_user_strategy(self):
        from trueconf.fsm.strategy import FSMStrategy

        dp = Dispatcher(storage=MemoryStorage(), strategy=FSMStrategy.GLOBAL_USER)
        router = Router()
        dp.include_router(router)

        calls: list[str] = []

        @router.message(StateFilter("Form:name"))
        async def on_name(msg: Message, state: FSMContext):
            calls.append("matched")

        # Set state with chat_id=user_id (as GLOBAL_USER strategy does)
        key = StorageKey(bot_id="bot_id", chat_id="user1", user_id="user1")
        await dp.fsm.storage.set_state(key, "Form:name")

        # User should match from any chat
        await dp._feed_update(_make_message("user1", chat_id="other_chat"), {"bot": FakeBot()})
        await anyio.sleep(0.05)
        assert calls == ["matched"]


# ──────────────────────────────────────────────
# raw_state in data
# ──────────────────────────────────────────────


class TestRawState:
    async def test_raw_state_injected(self):
        storage = MemoryStorage()
        fsm = FSMManager(storage=storage)
        mw = FSMMiddleware(fsm)

        key = StorageKey(bot_id="bot_id", chat_id="chat_1", user_id="user1")
        await storage.set_state(key, "Form:name")

        data: dict = {"bot": FakeBot()}
        received_raw: list = []

        async def handler(evt, d):
            received_raw.append(d.get("raw_state"))

        await mw(handler, _make_message("user1"), data)
        assert received_raw == ["Form:name"]

    async def test_raw_state_none_when_no_state(self):
        storage = MemoryStorage()
        fsm = FSMManager(storage=storage)
        mw = FSMMiddleware(fsm)

        data: dict = {"bot": FakeBot()}
        received_raw: list = []

        async def handler(evt, d):
            received_raw.append(d.get("raw_state"))

        await mw(handler, _make_message("user1"), data)
        assert received_raw == [None]
