import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from codex_context_args import classify


SETTING = "model_context_window=640000"
TITLE = 'tui.terminal_title=["thread-id"]'
THREAD = "00000000-0000-7000-8000-000000000001"


class ContextArguments(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {}, clear=True).start()

    def assertLaunch(self, launch, window, argv, resume=False):
        self.assertIsNotNone(launch)
        self.assertEqual((launch.window, launch.argv, launch.resume), (window, argv, resume))

    def test_native_override_spellings_and_positive_toml_integers(self):
        for args in (
            ["-c", SETTING], ["-c" + SETTING], ["-c=" + SETTING],
            ["--config", SETTING], ["--config=" + SETTING],
            ["-c", " model_context_window = +640_000 "],
            ["-c", "model_context_window=0x9c400"],
        ):
            with self.subTest(args=args):
                self.assertLaunch(classify(args), 640000, [])
        value = 2**63 - 1
        self.assertEqual(classify(["-c", f"model_context_window={value}"]).window, value)

    def test_last_window_wins_across_command_and_other_args_keep_their_order(self):
        args = ["-m", "resume", "-c", SETTING, "--config=" + TITLE, "resume", "--last",
                "--include-non-interactive", "-C/tmp", "--config", "model_context_window=720000",
                "--no-alt-screen"]
        expected = ["-m", "resume", "--config=" + TITLE, "resume", "--last",
                    "--include-non-interactive", "-C/tmp", "--no-alt-screen"]
        self.assertLaunch(classify(args), 720000, expected, True)
        self.assertLaunch(classify(["-c", SETTING, "hello"]), 640000, ["hello"])
        self.assertLaunch(classify(["-c", SETTING, "resume", "help", "exec"]),
                          640000, ["resume", "help", "exec"], True)

    def test_model_and_directory_operands_are_opaque(self):
        args = ["-C", "app-server", "--model=resume", "--strict-config", "normal prompt"]
        self.assertLaunch(classify([*args, "-c", SETTING]), 640000, args)
        self.assertIsNone(classify(["-c", SETTING, "--model"]))
        self.assertIsNone(classify(["-c", SETTING, "--model", "--no-alt-screen"]))

    def test_image_values_end_at_original_option_boundary(self):
        args = ["--image", "exec", "resume", "-c", SETTING, "hello"]
        self.assertLaunch(classify(args), 640000, ["--image=exec", "--image=resume", "hello"])
        args = ["-i", "screenshot", "-c", SETTING, "resume", "--all"]
        self.assertLaunch(classify(args), 640000, ["--image=screenshot", "resume", "--all"], True)
        args = ["--image", "left", "right", "--model=astra", "the prompt"]
        self.assertLaunch(classify(["-c", SETTING, *args]), 640000, args)
        args = ["-i=file", "resume", "some name", "a prompt"]
        self.assertLaunch(classify(["-c", SETTING, *args]), 640000, args, True)

    def test_end_of_options_protects_literal_arguments(self):
        for trailing in (["resume"], ["exec"], ["-c" + SETTING], ["--no-daemon"], []):
            with self.subTest(trailing=trailing):
                self.assertLaunch(classify(["-c", SETTING, "--", *trailing]), 640000, ["--", *trailing])
        self.assertIsNone(classify(["--", "-c", SETTING]))

    def test_only_the_shared_local_remote_is_consumed(self):
        with tempfile.TemporaryDirectory() as directory:
            socket = Path(directory) / "control.sock"
            target = Path(directory) / "target.sock"
            target.touch()
            socket.symlink_to(target)
            for remote in (["--remote", "unix://"], ["--remote=unix://" + str(socket)],
                           ["--remote", "unix://" + str(target)]):
                with self.subTest(remote=remote):
                    self.assertLaunch(classify(["-c", TITLE, *remote, "-c", SETTING], socket), 640000, ["-c", TITLE])
            for remote in ("ws://localhost", "unix:///other/socket", "unix://relative", ""):
                self.assertIsNone(classify(["-c", SETTING, "--remote=" + remote], socket))
            self.assertIsNone(classify(["-c", SETTING, "--remote", "unix://", "--remote", "unix://"], socket))

    def test_native_validation_handles_invalid_windows(self):
        for value in ("", "word", "0", "-1", "3.5", "true", "'1000'", "5_0.0", "0o8",
                      "01", str(2**63), "1\nother=2", "{a=1}", "[100]"):
            with self.subTest(value=value):
                self.assertIsNone(classify(["--config", "model_context_window=" + value]))
        for args in (["-c"], ["--config", "--"], ["-c", "model_context_window"]):
            self.assertIsNone(classify(args))

    def test_other_overrides_and_explicit_native_modes_pass_the_whole_invocation_through(self):
        for args in (["--config", 'model="other"'], ["-cmodel_provider=vendor"],
                     ["-c", "model_reasoning_effort=high"], ["--enable", "feature"],
                     ["--no-daemon"], ["--profile=long"], ["-pshort"], ["--local-provider", "ollama"],
                     ["--oss"], ["--search"], ["--remote-auth-token-env", "MY_KEY"], ["--future"],
                     ["--add-dir", "/tmp"], ["--worktree"], ["--sandbox", "read-only"],
                     ["--ask-for-approval=on-request"], ["--dangerously-bypass-hook-trust"],
                     ["--help"], ["--version"]):
            with self.subTest(args=args):
                self.assertIsNone(classify(["-c", SETTING, *args]))
                self.assertIsNone(classify([*args, "-c", SETTING]))
        self.assertIsNone(classify(["-c", TITLE, "model_context_window=123"]))
        with patch.dict(os.environ, {"CODEX_EXEC_SERVER_URL": "fixture"}):
            self.assertIsNone(classify(["-c", SETTING]))

    def test_other_commands_and_wrong_number_of_positionals_remain_native(self):
        for command in ("agents", "exec", "e", "fork", "review", "app-server", "apply", "a", "login",
                        "tcp-tunnel", "responses-api-proxy", "git-credential", "execpolicy", "help"):
            with self.subTest(command=command):
                self.assertIsNone(classify(["-c", SETTING, command]))
        self.assertIsNone(classify(["some-new-command", "argument", "-c", SETTING]))
        self.assertIsNone(classify(["-c", SETTING, "resume", "id", "prompt", "extra"]))

    def test_new_chat_attaches_with_original_directory_model_images_and_prompt(self):
        args = ["-C", "relative/path", "-mastra", "-i", "img.png", "-c", SETTING, "--", "-literal prompt"]
        launch = classify(args)
        self.assertEqual(launch.cwd, os.path.abspath("relative/path"))
        self.assertTrue(launch.explicit_cwd)
        self.assertEqual(launch.model, "astra")
        self.assertIsNone(launch.selector)
        self.assertEqual(launch.attach_argv(THREAD),
                         ["resume", THREAD, "-C", "relative/path", "-mastra", "-i", "img.png", "--", "-literal prompt"])

    def test_name_or_uuid_is_replaced_and_native_flag_scopes_stay_intact(self):
        for selector in ("named chat", THREAD):
            with self.subTest(selector=selector):
                args = ["-m", "root-model", "-Croot", "--remote", "unix://", "resume", "--all",
                        "--cd=sub", "-c", TITLE, "--model=submodel", "--include-non-interactive",
                        "--config=" + SETTING, "--", selector, "-prompt"]
                launch = classify(args)
                self.assertEqual(launch.model, "submodel")
                self.assertEqual(launch.cwd, os.path.abspath("sub"))
                self.assertEqual(launch.selector, selector)
                self.assertTrue(launch.all_sessions and launch.include_non_interactive)
                self.assertFalse(launch.last)
                self.assertEqual(launch.attach_argv(THREAD),
                                 ["-m", "root-model", "-Croot", "resume", THREAD, "--cd=sub", "-c", TITLE,
                                  "--model=submodel", "--", "-prompt"])

    def test_last_keeps_its_optional_prompt_and_an_empty_picker_has_no_selector(self):
        args = ["-c", SETTING, "resume", "--last", "--all", "--include-non-interactive", "--", "-i"]
        launch = classify(args)
        self.assertTrue(launch.last and launch.all_sessions and launch.include_non_interactive)
        self.assertIsNone(launch.selector)
        self.assertEqual(launch.attach_argv(THREAD), ["resume", THREAD, "--", "-i"])
        self.assertIsNone(classify([*args, "second positional"]))
        picker = classify(["-c", SETTING, "resume"])
        self.assertFalse(picker.last or picker.all_sessions or picker.include_non_interactive or picker.explicit_cwd)
        self.assertIsNone(picker.selector)
        self.assertIsNone(picker.model)
        self.assertEqual(picker.cwd, os.getcwd())
        self.assertEqual(picker.attach_argv(THREAD), ["resume", THREAD])

    def test_selector_removal_keeps_image_boundaries_on_each_side_of_resume(self):
        args = ["-i", "front", "-c", SETTING, "resume", "--image", "back", "--all", "chosen", "prompt"]
        launch = classify(args)
        self.assertEqual(launch.selector, "chosen")
        self.assertEqual(launch.attach_argv(THREAD), ["--image=front", "resume", THREAD, "--image=back", "prompt"])

    def test_native_rejects_repeated_options_within_one_scope(self):
        for args in (["-m", "old", "--model=new"], ["-Cfoo", "--cd", "bar"], ["resume", "--last", "--last"]):
            self.assertIsNone(classify(["-c", SETTING, *args]))


if __name__ == "__main__":
    unittest.main()
