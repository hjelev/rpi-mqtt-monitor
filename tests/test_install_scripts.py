"""Tests for install.sh and remote_install.sh. Run with: python -m unittest discover tests

Nothing is installed or removed: single functions are run in a temporary folder, and
sudo, crontab, systemctl and git are replaced by a stub that only logs its call."""

import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

# Defines the named functions of a script without running the script itself.
LOAD = r'''
load() { local script="$1" name; shift
    for name in "$@"; do eval "$(sed -n "/^${name}() {/,/^}/p" "$script")"; done; }
'''


@unittest.skipIf(shutil.which('bash') is None, "bash not installed")
class ScriptTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)

    def bash(self, script, *args, **kwargs):
        return subprocess.run(['bash', '-c', LOAD + script, 'bash'] + list(args), cwd=self.tmp,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              universal_newlines=True, timeout=30, **kwargs)


class ConfigPromptTests(ScriptTestCase):
    def configure(self, function, answers):
        os.makedirs(os.path.join(self.tmp, 'src'), exist_ok=True)
        path = os.path.join(self.tmp, 'src', 'config.py')
        shutil.copy(os.path.join(ROOT, 'src', 'config.py.example'), path)
        result = self.bash(
            'load "$1/install.sh" sed_escape set_config_text mqtt_configuration hass_api_configuration\n'
            'ask() { :; }; printm() { :; }; print_info() { :; }; print_green() { :; }\n' + function,
            ROOT, input='\n'.join(answers) + '\n')
        self.assertEqual(result.returncode, 0, result.stdout)
        config = {}
        with open(path) as f:
            exec(f.read(), config)
        return config

    def mqtt(self, password='pw', user='me', port='', topic='', uns=''):
        return self.configure('mqtt_configuration', [
            'broker', user, password, 'n', 'n', port, topic, uns, 'n', 'n'])

    def test_password_is_saved_as_typed(self):
        for password in ('ab"cd', "ab'cd", 'ab\\cd', 'end\\', 'a\\"b', 'a|b&c/d#e$f`g', ' pad ', 'pässwörd'):
            with self.subTest(password=password):
                self.assertEqual(self.mqtt(password)['mqtt_password'], password)

    def test_answers_do_not_leak_into_other_settings(self):
        config = self.mqtt(password='x1883y', user='username1883', port='8883')
        self.assertEqual(config['mqtt_password'], 'x1883y')
        self.assertEqual(config['mqtt_user'], 'username1883')
        self.assertEqual(config['mqtt_port'], '8883')

    def test_defaults_and_topics(self):
        config = self.mqtt()
        self.assertEqual((config['mqtt_host'], config['mqtt_port'], config['mqtt_topic_prefix'],
                          config['mqtt_uns_structure']), ('broker', '1883', 'rpi-MQTT-monitor', ''))
        config = self.mqtt(topic='pi"s', uns='site\\a')
        self.assertEqual((config['mqtt_topic_prefix'], config['mqtt_uns_structure']),
                         ('pi"s', 'site\\a/'))

    def test_websocket_path(self):
        config = self.configure('mqtt_configuration', [
            'broker', 'me', 'pw', 'n', 'y', '/w"s', '', '', '', 'n', 'n'])
        self.assertEqual((config['mqtt_websocket_path'], config['mqtt_port']), ('/w"s', '9001'))

    def test_hass_api_settings(self):
        config = self.configure('hass_api_configuration', ['', 'to"k\\en'])
        self.assertEqual((config['hass_host'], config['hass_token']),
                         ('http://localhost:8123', 'to"k\\en'))


class InstallStepTests(ScriptTestCase):
    """Steps of install.sh, with the commands they use replaced by shell functions."""
    STUBS = ('ask() { :; }; printm() { :; }; print_info() { echo "$1"; }; print_warn() { echo "$1"; }\n'
             'print_yellow() { echo "$1"; }\n'
             'print_green() { echo "$1"; }; print_err() { echo "ERROR $1"; }\n'
             'deactivate() { :; }; dpkg() { echo python3-venv; }; sudo() { echo "SUDO $*"; }\n'
             'crontab() { if [ "$1" = -l ]; then echo "$CRON"; else cat "$1" > installed; fi; }\n')

    def step(self, function, commands, config='', answers='', cron=''):
        os.makedirs(os.path.join(self.tmp, 'src'), exist_ok=True)
        path = os.path.join(self.tmp, 'src', 'config.py')
        with open(path, 'w') as f:
            f.write(config)
        result = self.bash('load "$1/install.sh" ' + function + '\n' + self.STUBS + commands,
                           ROOT, input=answers, env=dict(os.environ, CRON=cron))
        with open(path) as f:
            return result, f.read()

    def test_failed_packages_stop_the_installer(self):
        result, _ = self.step('install_requirements',
                              'pip_run=false; install_requirements; echo CONTINUED')
        self.assertEqual(result.returncode, 1)
        self.assertIn('ERROR', result.stdout)
        self.assertNotIn('CONTINUED', result.stdout)
        result, _ = self.step('install_requirements',
                              'pip_run=true; install_requirements; echo CONTINUED')
        self.assertIn('CONTINUED', result.stdout)

    def test_failed_venv_stops_the_installer(self):
        result, _ = self.step('create_venv', 'python=false; create_venv; echo CONTINUED')
        self.assertEqual(result.returncode, 1)
        self.assertNotIn('CONTINUED', result.stdout)

    def test_cron_interval_is_written_to_the_config(self):
        for answer, seconds in (('10', 600), ('', 120), ('08', 480)):
            with self.subTest(answer=answer):
                result, config = self.step(
                    'set_interval cron_schedule set_cron', 'python=python3; hass_api=; set_cron',
                    config='service_sleep_time = 120\nexpire_after_time = 3*service_sleep_time\n',
                    answers=answer + '\n')
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertIn('service_sleep_time = {}\n'.format(seconds), config)

    def test_cron_schedule(self):
        for minutes, expected in (('1', '*/1 * * * *'), ('08', '*/8 * * * *'), ('59', '*/59 * * * *'),
                                  ('60', '0 */1 * * *'), ('120', '0 */2 * * *'), ('1440', '0 0 * * *'),
                                  ('0', ''), ('90', ''), ('1500', ''), ('abc', ''), ('-5', ''), ('2 3', '')):
            with self.subTest(minutes=minutes):
                result = self.bash('load "$1/install.sh" cron_schedule; cron_schedule "$2"', ROOT, minutes)
                self.assertEqual(result.stdout.strip(), expected)
                self.assertEqual(result.returncode == 0, bool(expected))

    def test_cron_asks_again_until_the_interval_is_possible(self):
        result, config = self.step('set_interval cron_schedule set_cron',
                                   'python=python3; hass_api=; set_cron',
                                   config='service_sleep_time = 120\n', answers='90\nabc\n120\n')
        self.assertEqual(result.stdout.count('Please enter'), 2)
        self.assertEqual(config, 'service_sleep_time = 7200\n')
        with open(os.path.join(self.tmp, 'installed')) as f:
            self.assertIn('0 */2 * * * cd ', f.read())

    def test_connection_mode_of_a_kept_config(self):
        unset = 'mqtt_host = "ip address or host"\n', 'hass_host = "your_hass_host"\n'
        mqtt, api = 'mqtt_host = "broker"\n', 'hass_host = "http://ha:8123"\n'
        job = '*/2 * * * * python /x/src/rpi-cpu2mqtt.py'
        for config, cron, expected in (
                (unset[0] + api, '', ' --hass_api'),
                (mqtt + unset[1], '', ''),
                (mqtt + api, '', ''),
                (mqtt + api, job + ' --hass_api', ' --hass_api'),
                (mqtt + api, job, ''),
                (unset[0] + unset[1], '', '')):
            with self.subTest(config=config, cron=cron):
                result, _ = self.step('detect_connection', 'SERVICE_FILE=service; detect_connection; echo "mode=[$hass_api]"',
                                      config=config, cron=cron)
                self.assertIn('mode=[{}]'.format(expected), result.stdout)
        with open(os.path.join(self.tmp, 'service'), 'w') as f:
            f.write('ExecStart=python rpi-cpu2mqtt.py --service --hass_api\n')
        result, _ = self.step('detect_connection', 'SERVICE_FILE=service; detect_connection; echo "mode=[$hass_api]"',
                              config=mqtt + api)
        self.assertIn('mode=[ --hass_api]', result.stdout)

    def test_installed_version_is_the_plain_tag(self):
        with open(os.path.join(ROOT, 'install.sh')) as f:
            self.assertIn('git describe --tags --abbrev=0', f.read())


class DownloadTests(ScriptTestCase):
    def main(self, clone, pull='true'):
        """Run main() of remote_install.sh; git clone and pull are the given commands."""
        return self.bash('load "$1/remote_install.sh" main\n' + InstallStepTests.STUBS +
                         'welcome() { :; }; print_section() { :; }\n'
                         'git() { case "$1" in clone) echo CLONE; ' + clone + ' ;; pull) ' + pull + ' ;; esac; }\n'
                         'bash() { echo "RUN $* in $(basename "$PWD")"; }\nmain', ROOT)

    def test_failed_download_stops(self):
        result = self.main('false')
        self.assertEqual(result.returncode, 1)
        self.assertIn('ERROR', result.stdout)
        self.assertNotIn('RUN', result.stdout)

    def test_download_is_installed(self):
        self.assertIn('RUN install.sh in rpi-mqtt-monitor', self.main('mkdir rpi-mqtt-monitor').stdout)

    def test_existing_download_is_used_again(self):
        os.makedirs(os.path.join(self.tmp, 'rpi-mqtt-monitor', '.git'))
        result = self.main('false', pull='false')
        self.assertNotIn('CLONE', result.stdout)
        self.assertIn('RUN install.sh in rpi-mqtt-monitor', result.stdout)


class UninstallTests(ScriptTestCase):
    def make_install(self, path):
        os.makedirs(os.path.join(path, 'src'))
        for name in ('install.sh', 'rpi-mqtt-monitor.service', os.path.join('src', 'rpi-cpu2mqtt.py')):
            open(os.path.join(path, name), 'w').close()

    def uninstall(self, folder):
        """Run the uninstaller from folder and answer no, so that it removes nothing
        whatever it thinks of the folder."""
        stubs = os.path.join(self.tmp, 'stubs')
        self.log = os.path.join(self.tmp, 'calls.log')
        os.makedirs(stubs)
        for name in ('sudo', 'crontab', 'systemctl', 'git'):
            stub = os.path.join(stubs, name)
            with open(stub, 'w') as f:
                f.write('#!/bin/sh\necho "$0 $*" >> "{}"\n'.format(self.log))
            os.chmod(stub, 0o755)
        script = shutil.copy(os.path.join(ROOT, 'remote_install.sh'), folder)
        env = dict(os.environ, PATH=stubs + os.pathsep + os.environ['PATH'])
        return subprocess.run(['bash', script, 'uninstall'], cwd=self.tmp, env=env, input='n\n',
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              universal_newlines=True, timeout=30)

    def test_downloaded_copy_refuses_before_asking(self):
        folder = os.path.join(self.tmp, 'Downloads')
        os.makedirs(folder)
        result = self.uninstall(folder)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('nothing was removed', result.stdout)
        self.assertNotIn('Are you sure', result.stdout)
        self.assertFalse(os.path.exists(self.log))

    def test_installation_is_accepted_and_named_in_the_prompt(self):
        folder = os.path.join(self.tmp, 'rpi-mqtt-monitor')
        self.make_install(folder)
        result = self.uninstall(folder)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('This deletes ' + folder, result.stdout)
        self.assertIn('Uninstallation cancelled', result.stdout)
        self.assertFalse(os.path.exists(self.log))

    def test_home_folder_is_never_an_installation(self):
        self.make_install(os.path.join(self.tmp, 'home'))
        check = 'load "$1/remote_install.sh" is_install_dir; HOME="$2"; is_install_dir "$3"'
        home = os.path.join(self.tmp, 'home')
        self.assertEqual(self.bash(check, ROOT, '/nonexistent', home).returncode, 0)
        self.assertNotEqual(self.bash(check, ROOT, home, home).returncode, 0)

    def test_this_repository_is_an_installation(self):
        check = 'load "$1/remote_install.sh" is_install_dir; HOME=/nonexistent; is_install_dir "$1"'
        self.assertEqual(self.bash(check, ROOT).returncode, 0)


if __name__ == '__main__':
    unittest.main()
