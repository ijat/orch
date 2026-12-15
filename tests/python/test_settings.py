"""orch setting get|set: defaults, round trip, ORCH_DIR / ORCH_DATA scoping, malformed file, refusals."""
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "plugin", "bin"))

import test_core as core  # noqa: E402
from orchlib import doctor, settings  # noqa: E402


class TestSetting(core.Base):
    def file(self):
        return os.path.join(self.root, ".orch-settings.json")

    def test_default_is_off_and_nothing_is_written(self):
        out, err = self.ok("setting", "get", "mythos_review")
        self.assertEqual((out, err), ("off\n", ""))
        self.assertFalse(os.path.exists(self.file()))

    def test_set_get_round_trip_and_the_file_keeps_other_keys(self):
        self.ok("setting", "set", "mythos_review", "on")
        self.assertEqual(self.ok("setting", "get", "mythos_review")[0], "on\n")
        with open(self.file(), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"mythos_review": "on"})
        with open(self.file(), "w", encoding="utf-8", newline="\n") as fh:
            json.dump({"mythos_review": "on", "other": [1]}, fh)
        self.ok("setting", "set", "mythos_review", "off")
        with open(self.file(), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"mythos_review": "off", "other": [1]})
        self.assertEqual(self.ok("setting", "get", "mythos_review")[0], "off\n")

    def test_orch_dir_scopes_the_file_and_the_real_one_is_never_touched(self):
        real = os.path.join(self.home, ".claude", "orch-data", "settings.json")
        self.ok("setting", "set", "mythos_review", "on")
        self.assertTrue(os.path.isfile(self.file()))
        self.assertFalse(os.path.exists(real))
        other = os.path.join(self.tmp, "other-tasks")
        self.assertEqual(self.ok("setting", "get", "mythos_review", env={"ORCH_DIR": other})[0], "off\n")

    def test_orch_data_moves_the_file_to_the_data_root(self):
        data = os.path.join(self.tmp, "data")
        env = {"ORCH_DATA": data}
        self.ok("setting", "set", "mythos_review", "on", env=env)
        self.assertTrue(os.path.isfile(os.path.join(data, "settings.json")))
        self.assertEqual(self.ok("setting", "get", "mythos_review", env=env)[0], "on\n")
        self.assertFalse(os.path.exists(self.file()))

    def test_no_orch_dir_reads_the_real_data_root(self):
        with mock.patch.dict(os.environ, {"HOME": self.home}):
            for k in ("ORCH_DIR", "ORCH_DATA"):
                os.environ.pop(k, None)
            self.assertEqual(settings.settings_path(), os.path.join(self.home, ".claude", "orch-data", "settings.json"))

    def test_agent_docs_defaults_to_off_takes_on_off_and_refuses_the_rest(self):
        self.assertEqual(self.ok("setting", "get", "agent_docs")[0], "off\n")
        self.ok("setting", "set", "agent_docs", "on")
        self.assertEqual(self.ok("setting", "get", "agent_docs")[0], "on\n")
        err = self.refuse(1, "setting", "set", "agent_docs", "maybe")
        self.assertIn("must be one of: on | off", err)
        self.assertEqual(self.ok("setting", "get", "agent_docs")[0], "on\n")

    def test_memory_global_offered_defaults_to_no_and_takes_yes_no(self):
        self.assertEqual(self.ok("setting", "get", "memory_global_offered")[0], "no\n")
        self.ok("setting", "set", "memory_global_offered", "yes")
        self.assertEqual(self.ok("setting", "get", "memory_global_offered")[0], "yes\n")
        self.assertIn("must be one of", self.refuse(1, "setting", "set", "memory_global_offered", "maybe"))
        with open(self.file(), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"memory_global_offered": "yes"})

    def test_artifact_autoprune_defaults_on_and_takes_on_off(self):
        self.assertEqual(self.ok("setting", "get", "artifact_autoprune")[0], "on\n")
        self.ok("setting", "set", "artifact_autoprune", "off")
        self.assertEqual(self.ok("setting", "get", "artifact_autoprune")[0], "off\n")
        self.assertIn("must be one of: on | off", self.refuse(1, "setting", "set", "artifact_autoprune", "maybe"))

    def test_tool_view_settings_default_on_and_take_on_off(self):
        for name in ("outline_reads", "compact_grep"):
            self.assertEqual(self.ok("setting", "get", name)[0], "on\n")
            self.ok("setting", "set", name, "off")
            self.assertEqual(self.ok("setting", "get", name)[0], "off\n")
            self.assertIn("must be one of: on | off", self.refuse(1, "setting", "set", name, "maybe"))

    def test_session_tracking_defaults_on_and_takes_on_off(self):
        self.assertEqual(self.ok("setting", "get", "session_tracking")[0], "on\n")
        self.ok("setting", "set", "session_tracking", "off")
        self.assertEqual(self.ok("setting", "get", "session_tracking")[0], "off\n")
        self.assertIn("must be one of: on | off", self.refuse(1, "setting", "set", "session_tracking", "maybe"))

    def stored(self):
        with open(self.file(), encoding="utf-8") as fh:
            return json.load(fh)

    def write(self, data):
        with open(self.file(), "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh)

    def get(self, name):
        return self.ok("setting", "get", name)[0]

    def test_the_project_agent_defaults(self):
        self.assertEqual([self.get(n) for n in ("project_agents", "project_agents_max", "project_agent_idle_min")],
                         ["auto\n", "6\n", "30\n"])
        self.assertFalse(os.path.exists(self.file()))

    def test_project_agents_takes_auto_offer_off_and_exits_2_for_the_rest(self):
        for value in ("auto", "offer", "off"):
            self.assertEqual(self.ok("setting", "set", "project_agents", value)[0], value + "\n")
            self.assertEqual(self.get("project_agents"), value + "\n")
        before = self.stored()
        for argv in (["on"], ["AUTO"], [""], []):
            err = self.refuse(2, "setting", "set", "project_agents", *argv)
            self.assertIn("must be one of: auto | offer | off", err)
        self.assertEqual(self.stored(), before)

    def test_the_integer_settings_take_their_bounds_and_are_stored_as_integers(self):
        for name, low, high in (("project_agents_max", 1, 20), ("project_agent_idle_min", 5, 1440)):
            for value in (low, high):
                self.assertEqual(self.ok("setting", "set", name, str(value))[0], "%d\n" % value)
                self.assertIs(type(self.stored()[name]), int)
                self.assertEqual((self.stored()[name], self.get(name)), (value, "%d\n" % value))
        self.assertEqual(self.ok("setting", "set", "project_agents_max", "007")[0], "7\n")
        self.assertEqual(self.stored()["project_agents_max"], 7)

    def test_a_bad_integer_exits_2_and_changes_nothing(self):
        bad = {"project_agents_max": ["0", "21", "x", "5.0", "-1", "+5", " 5", "5\n", "\u0665", "1" * 5000, ""],
               "project_agent_idle_min": ["4", "1441", "x", "30.0"]}
        for name, values in bad.items():
            for value in values:
                self.assertIn("must be an integer from", self.refuse(2, "setting", "set", name, value), value)
            self.refuse(2, "setting", "set", name)
        self.assertFalse(os.path.exists(self.file()))
        self.write({"project_agents_max": 3})
        self.refuse(2, "setting", "set", "project_agents_max", "0")
        self.assertEqual(self.stored(), {"project_agents_max": 3})

    def test_a_stored_value_that_is_not_an_integer_in_range_reads_as_the_default(self):
        for value in ("7", True, False, 7.0, 0, 21, None, [7], {"a": 7}):
            self.write({"project_agents_max": value})
            self.assertEqual(self.get("project_agents_max"), "6\n", repr(value))
        for value in (4, 1441, "30"):
            self.write({"project_agent_idle_min": value})
            self.assertEqual(self.get("project_agent_idle_min"), "30\n", repr(value))
        self.write({"project_agents": True})
        self.assertEqual(self.get("project_agents"), "auto\n")
        self.write({"project_agents_max": 7, "project_agent_idle_min": 31})
        self.assertEqual((settings.SETTINGS["project_agents_max"][0], self.get("project_agents_max"),
                          self.get("project_agent_idle_min")), (6, "7\n", "31\n"))

    def test_doctor_judges_the_integer_settings_the_same_way(self):
        with mock.patch.dict(os.environ, self.env):
            self.write({"project_agents_max": 20, "project_agent_idle_min": 5})
            self.assertIn("readable", str(doctor.check_settings_orch(None)))
            self.write({"project_agents_max": "7", "project_agent_idle_min": True})
            self.assertIn("value not allowed for project_agent_idle_min, project_agents_max",
                          str(doctor.check_settings_orch(None)))

    def check_choice(self, name, default, values, bad):
        """default, each valid value round-trips, a bad one (or none) exits 1 and changes nothing."""
        self.assertEqual(self.get(name), default + "\n")
        self.assertFalse(os.path.exists(self.file()))
        for value in values:
            self.assertEqual(self.ok("setting", "set", name, value)[0], value + "\n")
            self.assertEqual((self.get(name), self.stored()[name]), (value + "\n", value))
        before = self.stored()
        for value in bad:
            self.assertIn("must be one of: " + " | ".join(values), self.refuse(1, "setting", "set", name, value), value)
        self.refuse(1, "setting", "set", name)
        self.assertEqual(self.stored(), before)

    def test_fresh_resume(self):
        self.check_choice("fresh_resume", "auto", ("off", "suggest", "auto"), ("on", "AUTO", "offer", ""))

    def test_fresh_checkpoint(self):
        self.check_choice("fresh_checkpoint", "auto", ("off", "suggest", "auto"), ("on", "Suggest", "offer", ""))

    def test_fresh_adhoc(self):
        self.check_choice("fresh_adhoc", "on", ("on", "off"), ("auto", "yes", "ON", ""))

    def test_instructions(self):
        self.check_choice("instructions", "inject", ("inject", "file"), ("on", "Inject", "both", ""))

    def test_fresh_threshold_k(self):
        self.assertEqual(self.get("fresh_threshold_k"), "250\n")
        self.assertFalse(os.path.exists(self.file()))
        for value in (50, 150, 900):
            self.assertEqual(self.ok("setting", "set", "fresh_threshold_k", str(value))[0], "%d\n" % value)
            self.assertIs(type(self.stored()["fresh_threshold_k"]), int)
            self.assertEqual((self.stored()["fresh_threshold_k"], self.get("fresh_threshold_k")), (value, "%d\n" % value))
        before = self.stored()
        for value in ("49", "901", "x", "250.0", "-1", "+250", " 250", "", "1" * 5000):
            self.assertIn("must be an integer from 50 to 900", self.refuse(1, "setting", "set", "fresh_threshold_k", value), value)
        self.refuse(1, "setting", "set", "fresh_threshold_k")
        self.assertEqual(self.stored(), before)

    def test_fresh_boundary(self):
        self.check_choice("fresh_boundary", "auto", ("off", "suggest", "auto"), ("on", "Auto", "offer", ""))

    def test_fresh_boundary_k(self):
        self.assertEqual(self.get("fresh_boundary_k"), "100\n")
        self.assertFalse(os.path.exists(self.file()))
        for value in (50, 100, 900):
            self.assertEqual(self.ok("setting", "set", "fresh_boundary_k", str(value))[0], "%d\n" % value)
            self.assertIs(type(self.stored()["fresh_boundary_k"]), int)
            self.assertEqual(self.get("fresh_boundary_k"), "%d\n" % value)
        before = self.stored()
        for value in ("49", "901", "x", "100.0", "-1", ""):
            self.assertIn("must be an integer from 50 to 900", self.refuse(1, "setting", "set", "fresh_boundary_k", value), value)
        self.assertEqual(self.stored(), before)

    def test_a_stored_fresh_value_that_is_not_allowed_reads_as_the_default(self):
        for name, default, bad in (("fresh_resume", "auto", ("on", True, 3)), ("fresh_checkpoint", "auto", ("offer", None)),
                                   ("fresh_adhoc", "on", ("auto", False)), ("instructions", "inject", ("both", 1)),
                                   ("fresh_threshold_k", "250", ("250", 49, 901, True)),
                                   ("fresh_boundary", "auto", ("on", True, 3)), ("fresh_boundary_k", "100", ("100", 49, 901, True))):
            for value in bad:
                self.write({name: value})
                self.assertEqual(self.get(name), default + "\n", (name, value))

    def test_unknown_name_and_bad_values_exit_1(self):
        self.assertIn("unknown setting", self.refuse(1, "setting", "get", "nope"))
        self.assertIn("unknown setting", self.refuse(1, "setting", "set", "nope", "on"))
        self.assertIn("must be one of", self.refuse(1, "setting", "set", "mythos_review", "maybe"))
        self.assertIn("must be one of", self.refuse(1, "setting", "set", "mythos_review"))
        self.refuse(1, "setting", "get", "mythos_review", "on")
        self.assertFalse(os.path.exists(self.file()))

    def test_a_malformed_file_is_the_default_with_one_warning(self):
        for body in ("not json", "[1, 2]", '{"mythos_review": 3}', '{"mythos_review": "yes"}', ""):
            with open(self.file(), "w", encoding="utf-8", newline="\n") as fh:
                fh.write(body)
            rc, out, err = self.run_orch("setting", "get", "mythos_review")
            self.assertEqual((rc, out), (0, "off\n"), body)
            self.assertLessEqual(len(err.strip().splitlines()), 1, body)
        with open(self.file(), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("not json")
        _, _, err = self.run_orch("setting", "get", "mythos_review")
        self.assertIn("using the defaults", err)
        # a set over a malformed file repairs it
        self.ok("setting", "set", "mythos_review", "on")
        self.assertEqual(self.ok("setting", "get", "mythos_review")[0], "on\n")

    def test_a_development_copy_without_orch_dir_refuses_to_set(self):
        env = {"ORCH_DIR": "", "ORCH_DATA": ""}
        self.assertIn("development copy", self.refuse(1, "setting", "set", "mythos_review", "on", env=env))


if __name__ == "__main__":
    unittest.main()
