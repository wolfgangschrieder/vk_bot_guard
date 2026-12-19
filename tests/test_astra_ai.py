import unittest

import astra_ai
import astra_stt


class AstraAiTests(unittest.TestCase):
    def test_parse_admin_commands(self):
        self.assertEqual(astra_ai._parse_command("/астра помощь")["action"], "help")
        self.assertEqual(astra_ai._parse_command("/astra анализ 7д")["period"], 7 * 86400)
        self.assertEqual(astra_ai._parse_command("/ai анализ 30д")["period"], 30 * 86400)
        self.assertEqual(astra_ai._parse_command("/астра вопрос кто предложил встречу")["action"], "question")
        self.assertEqual(astra_ai._parse_command("/астра найти шашлык")["action"], "topic")

    def test_parse_participant_id_and_period(self):
        parsed = astra_ai._parse_command("/астра участник id123 7д")
        self.assertEqual(parsed["author_id"], 123)
        self.assertEqual(parsed["period"], 7 * 86400)

    def test_unrelated_commands_are_ignored(self):
        self.assertIsNone(astra_ai._parse_command("/профиль"))
        self.assertIsNone(astra_ai._parse_command("астра анализ 7д"))

    def test_voice_url_allowlist(self):
        self.assertTrue(astra_stt._allowed_audio_url("https://cs1.vk.com/audio.ogg"))
        self.assertFalse(astra_stt._allowed_audio_url("http://cs1.vk.com/audio.ogg"))
        self.assertFalse(astra_stt._allowed_audio_url("https://example.com/audio.ogg"))


if __name__ == "__main__":
    unittest.main()
