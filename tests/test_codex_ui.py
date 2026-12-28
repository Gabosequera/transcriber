"""La conversación sin ventana: qué agente trabaja en el proyecto y qué se dice al aplicar. Todo inventado."""

from unittest.mock import Mock, patch

import test_review

import codex_podcast as podcast
import codex_ui
from editorial_io import read_json


class AgentTests(test_review.Workspace):
    def chosen(self):
        """Lo que se lee al abrir el proyecto otra vez."""
        return read_json(codex_ui.settings(self.w.layers.store)).get("agent")

    def test_the_agent_is_chosen_with_the_window_closed(self):
        studio = self.w.codex
        for agent in ("codex", "claude", "codex"):  # El primero ya era ese, pero nadie lo había elegido.
            studio.use(agent)
            self.assertEqual((studio.agent, self.chosen()), (agent, agent))

    def test_and_with_the_window_open(self):
        studio = self.w.codex
        studio._attach()
        parts = {name: Mock() for name in ("agents", "guide_status", "connected", "connect", "cancel_sign_in")}
        with patch.multiple(studio, win=Mock(), create=True, **parts):
            studio.use("claude")
            studio.use("claude")
            parts["agents"].set.assert_called_once_with("Claude")
            parts["connected"].assert_called_once_with()
            studio.use("codex")
            parts["connect"].assert_called_once_with()  # De esa cuenta aún no se conoce ningún modelo.
        self.assertEqual(self.chosen(), "codex")

    def test_a_project_without_one_opens_with_the_last_used_on_this_mac(self):
        studio = self.w.codex
        self.w.flow.remembered = "claude"
        studio._attach()
        self.assertEqual((studio.agent, codex_ui.elected({"agent": "codex"}, "claude")), ("claude", "codex"))
        self.assertEqual(codex_ui.elected({"model": "gpt-5.4"}, "claude"), "codex")  # De cuando solo había Codex.
        self.assertFalse(codex_ui.settings(self.w.layers.store).exists())  # Abrirla no lo elige.

    def test_it_is_not_changed_when_it_cannot_be(self):
        studio = self.w.codex
        studio.use("codex")
        with self.assertRaisesRegex(ValueError, "Elige Codex o Claude"):
            studio.use("otro")
        studio.busy = True
        with self.assertRaisesRegex(ValueError, "Espera"):
            studio.use("claude")
        studio.busy = False
        with patch.object(self.w.layers, "store", None), self.assertRaisesRegex(ValueError, "Primero procesa"):
            studio.use("claude")
        self.assertEqual((studio.agent, self.chosen()), ("codex", "codex"))


class AppliedTests(test_review.Workspace):
    def test_applying_says_how_long_the_episode_is_and_the_chat_keeps_its_line(self):
        self.propose()
        self.review.accept(ask=False)
        length = podcast.duration(self.w.trims)
        lasts = f"0:{int(length):02d}"
        self.assertEqual(self.w.pipeline_title.configure.call_args.kwargs["text"], f"Cortes aplicados · {lasts}")
        self.assertIn(f"Cortes aplicados · el episodio dura {lasts}. Míralo en Con cortes. ⌘Z lo deshace.", self.w.log)
        chat, = self.w.codex.base.rglob("chat-*.json")
        turn, = read_json(chat)["turns"]
        self.assertEqual(turn["agent"], "claude")
        self.assertRegex(turn["summary"], rf"\nDuración final · 00:{int(length):02d}\.\d{{3}}$")

    def test_applying_with_everything_kept_does_not_speak_of_cuts(self):
        self.propose()
        for piece in self.review.report.pieces:
            self.review.set_keep(piece["key"], True)
        self.review.accept(ask=False)
        self.assertFalse(any(c["enabled"] for c in self.w.trims["cuts"]))
        lasts = f"0:{int(podcast.duration(self.w.trims)):02d}"
        self.assertEqual(self.w.pipeline_title.configure.call_args.kwargs["text"], f"Sin cortes · {lasts}")
        self.assertIn(f"Sin cortes · el episodio dura {lasts}. ⌘Z lo deshace.", self.w.log)
