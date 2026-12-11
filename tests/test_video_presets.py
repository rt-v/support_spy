import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendVideo

from app.bot.handlers.group import command


class VideoPresetTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temp = self.enterContext(TemporaryDirectory())
        self.path = Path(temp) / "ans_presets.json"
        self.path.write_text(json.dumps({"text": "Hello", "photo": {"photo_file_id": "PHOTO"}}))
        self.enterContext(
            patch.multiple(
                command,
                PRESETS_FILE=self.path,
                _PRESETS_CACHE=None,
                _PRESETS_LOCK=asyncio.Lock(),
            )
        )
        self.manager = SimpleNamespace(
            config=SimpleNamespace(bot=SimpleNamespace(DEV_IDS={1}, ADMIN_IDS=set())),
            group_text={
                "message_not_sent": "Send failed",
                "blocked_by_user": "Blocked",
            },
        )
        self.user = SimpleNamespace(id=2, full_name="User", message_thread_id=3, message_silent_mode=False)
        self.storage = SimpleNamespace(
            get_by_message_thread_id=AsyncMock(return_value=self.user),
            update_user=AsyncMock(),
        )
        self.stats = SimpleNamespace(record_response=AsyncMock())
        self.rename = self.enterContext(patch.object(command, "edit_forum_topic_title", new_callable=AsyncMock))

    def message(self, text: str, caption: str | None = None, *, video: bool = False) -> SimpleNamespace:
        return SimpleNamespace(
            text=text,
            from_user=SimpleNamespace(id=1),
            reply_to_message=SimpleNamespace(
                video=SimpleNamespace(file_id="VIDEO"),
                photo=None,
                text=None,
                caption=caption,
            )
            if video
            else None,
            reply=AsyncMock(),
            reply_video=AsyncMock(),
            reply_photo=AsyncMock(),
        )

    def callback(self, key: str) -> SimpleNamespace:
        return SimpleNamespace(
            data=f"{command.ANS_CB_PREFIX}{key}",
            message=SimpleNamespace(message_thread_id=3, reply=AsyncMock()),
            from_user=SimpleNamespace(id=1, full_name="Operator"),
            answer=AsyncMock(),
            bot=SimpleNamespace(send_video=AsyncMock(), send_photo=AsyncMock(), send_message=AsyncMock()),
        )

    async def test_video_can_be_saved_reloaded_previewed_and_sent(self) -> None:
        msg = self.message("/add инструкция", "Удерживайте < 5 секунд", video=True)
        await command.add_preset_command(msg, self.manager)
        msg.reply.assert_awaited_once()
        presets = await command.reload_presets()
        self.assertEqual(
            presets["инструкция"],
            {"text": "Удерживайте < 5 секунд", "video_file_id": "VIDEO"},
        )

        show = self.message("/show инструкция")
        await command.show_preset_command(show, self.manager)
        show.reply_video.assert_awaited_once_with(
            video="VIDEO", caption="<b>инструкция</b>:\nУдерживайте &lt; 5 секунд"
        )

        callback = self.callback("инструкция")
        await command.ans_callback(callback, self.manager, self.storage, self.stats)
        callback.bot.send_video.assert_awaited_once_with(
            chat_id=2, video="VIDEO", caption="Удерживайте < 5 секунд", parse_mode=None
        )
        self.stats.record_response.assert_awaited_once()
        self.assertIn("[Видео]", callback.message.reply.await_args.args[0])

    async def test_edit_can_preview_video_without_caption(self) -> None:
        await command.edit_presets(self.message("/edit add clip", video=True), self.manager)
        show = self.message("/edit show clip")
        await command.edit_presets(show, self.manager)
        show.reply_video.assert_awaited_once_with(video="VIDEO", caption="<b>clip</b>:\n[без текста]")

    async def test_full_caption_is_sent_separately_during_preview(self) -> None:
        caption = "🙂" * 512
        await command.add_preset_command(self.message(f"/add clip {caption}", video=True), self.manager)
        show = self.message("/show clip")
        await command.show_preset_command(show, self.manager)
        show.reply_video.assert_awaited_once_with(video="VIDEO", caption="<b>clip</b>:")
        show.reply.assert_awaited_once_with(caption)

    async def test_long_caption_is_rejected(self) -> None:
        msg = self.message(f"/edit add clip {'🙂' * 513}", video=True)
        await command.edit_presets(msg, self.manager)
        self.assertIn("Подпись слишком длинная", msg.reply.await_args.args[0])
        self.assertNotIn("clip", await command.reload_presets())

    async def test_failed_write_preserves_previous_preset(self) -> None:
        with patch.object(command, "save_presets", new_callable=AsyncMock, side_effect=OSError):
            with self.assertRaises(OSError):
                await command.add_preset_command(self.message("/add text", video=True), self.manager)
        self.assertEqual((await command.get_presets())["text"], "Hello")

    async def test_failed_video_delivery_reports_error(self) -> None:
        await command.add_preset_command(self.message("/add clip", video=True), self.manager)
        callback = self.callback("clip")
        callback.bot.send_video.side_effect = TelegramBadRequest(
            method=SendVideo(chat_id=2, video="VIDEO"), message="wrong file identifier"
        )
        await command.ans_callback(callback, self.manager, self.storage, self.stats)
        callback.bot.send_video.assert_awaited_once_with(chat_id=2, video="VIDEO", caption=None, parse_mode=None)
        self.assertIn("Send failed", callback.message.reply.await_args.args[0])
        self.storage.update_user.assert_not_awaited()
        self.stats.record_response.assert_not_awaited()

    async def test_legacy_presets_still_send_text_and_photo(self) -> None:
        text = self.callback("text")
        await command.ans_callback(text, self.manager, self.storage, self.stats)
        text.bot.send_message.assert_awaited_once_with(chat_id=2, text="Hello")
        photo = self.callback("photo")
        await command.ans_callback(photo, self.manager, self.storage, self.stats)
        photo.bot.send_photo.assert_awaited_once_with(chat_id=2, photo="PHOTO", caption=None)

    async def test_help_mentions_video(self) -> None:
        msg = self.message("/help")
        await command.help_command(msg, self.manager)
        self.assertIn("ответом на фото или видео", msg.reply.await_args.args[0])
