"""Tests for src/configurator.py. Run with: python -m unittest discover tests"""

import os
import sys
import tempfile
import unittest
from unittest.mock import Mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, os.path.join(ROOT, 'src'))

import configurator

EXAMPLE = os.path.join(ROOT, 'src', 'config.py.example')
ENTER = 10


class ConfiguratorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, 'config.py')

    def edit(self, source, key, typed=None):
        """Load source, press Enter on key, enter typed (a string, or a function of the
        pre-filled text), save. Returns (file content, resulting config, ui)."""
        with open(self.path, 'w') as f:
            f.write(source)
        settings = configurator.parse_schema(EXAMPLE)
        configurator.merge_current_values(settings, configurator.parse_current_values(self.path))
        ui = configurator.ConfiguratorUI(Mock(), settings, self.path)
        ui.selected = [s.key for s in settings].index(key)
        ui._edit_line = lambda prompt, initial='': typed(initial) if callable(typed) else typed
        ui.handle_key(ENTER)
        ui.save()
        with open(self.path) as f:
            content = f.read()
        config = {}
        exec(content, config)
        return content, config, ui

    def test_ext_sensors_are_read_only(self):
        for source in ('ext_sensors = [["Housing", "ds18b20", "00", -300]]\n',
                       'ext_sensors = [\n    ["Housing", "ds18b20", "00", -300],  # attic\n]\n',
                       'ext_sensors = False\n'):
            with self.subTest(source=source):
                content, _, _ = self.edit(source, 'ext_sensors', 'x')
                self.assertEqual(content, source)

    def test_output_filename_is_edited_as_text(self):
        for source in ('output_filename = False\n', 'output_filename = "/dev/shm/a.txt"\n'):
            with self.subTest(source=source):
                _, config, _ = self.edit(source, 'output_filename', '/tmp/b.txt')
                self.assertEqual(config['output_filename'], '/tmp/b.txt')

    def test_switched_off_text_setting_starts_empty_and_can_stay_off(self):
        shown = []
        source = 'output_filename = False\n'
        content, _, _ = self.edit(source, 'output_filename', lambda text: shown.append(text) or text)
        self.assertEqual((shown, content), ([''], source))

    def test_special_characters_are_saved_as_typed(self):
        for text in ('abc#1', 'secret\\', 'pa\\new', '\\\\', 'a"b', "a'b", 'a"b\'c\\', '#', ''):
            for quote in '"\'':
                with self.subTest(text=text, quote=quote):
                    source = 'mqtt_password = {0}old{0}  # keep me\nqos = 1\n'.format(quote)
                    content, config, _ = self.edit(source, 'mqtt_password', text)
                    self.assertEqual(config['mqtt_password'], text)
                    self.assertEqual(config['qos'], 1)
                    self.assertIn('  # keep me\n', content)
                    # and it is shown again exactly like that
                    shown = []
                    self.edit(content, 'mqtt_password', lambda t: shown.append(t) or t)
                    self.assertEqual(shown, [text])

    def test_unchanged_value_keeps_its_source(self):
        source = 'mqtt_password = "a\\x41#\\\\"\n'
        content, _, ui = self.edit(source, 'mqtt_password', lambda text: text)
        self.assertEqual(content, source)
        self.assertFalse(ui.dirty)

    def test_last_assignment_is_the_one_edited(self):
        source = 'mqtt_user = "first"\nmqtt_user = "second"\n'
        content, config, _ = self.edit(source, 'mqtt_user', lambda text: text + '!')
        self.assertEqual(config['mqtt_user'], 'second!')
        self.assertIn('"first"', content)

    def test_type_follows_the_value_in_config(self):
        for source, key, expected in (
                ('mqtt_port = 1883\n', 'mqtt_port', 'int'),
                ('service_sleep_time = 2 * 60\n', 'service_sleep_time', 'complex'),
                ('mqtt_user = None\n', 'mqtt_user', 'str'),
                ('cpu_load = False\n', 'cpu_load', 'bool')):
            with self.subTest(source=source):
                settings = [s for s in configurator.parse_schema(EXAMPLE) if s.key == key]
                value = source.split(' = ')[1].strip()
                configurator.merge_current_values(settings, {key: value})
                self.assertEqual(settings[0].type, expected)

    def test_rest_of_the_example_config_is_preserved(self):
        with open(EXAMPLE) as f:
            source = f.read()
        content, config, _ = self.edit(source, 'cpu_load')
        self.assertIs(config['cpu_load'], False)
        self.assertEqual(content, source.replace('\ncpu_load = True\n', '\ncpu_load = False\n'))

    def test_saving_keeps_the_permissions(self):
        with open(self.path, 'w') as f:
            f.write('qos = 0\n')
        for mode in (0o600, 0o644):
            os.chmod(self.path, mode)
            configurator.write_back(self.path, {'qos': '1'})
            self.assertEqual(os.stat(self.path).st_mode & 0o777, mode)

    def test_assignments_inside_functions_are_ignored(self):
        source = 'def f():\n    qos = 5\n    return qos\n'
        content, config, _ = self.edit(source + 'qos = 0\n', 'qos', '2')
        self.assertEqual(content, source + 'qos = 2\n')


if __name__ == '__main__':
    unittest.main()
