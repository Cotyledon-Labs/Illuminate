import json
import os
import unittest


from tests.helpers import FakeSys
from illuminate.adapters.radiance import host as radiance_host
from illuminate.host import configs
from illuminate.host import files
from illuminate.host import miniyaml
from illuminate.host import process as host_process
from illuminate.host import redact

H = redact.hidden  # what the log keeps of a secret

# The engine configuration in the shape of deploy/compose/tp2.radiance.yaml in the engine repository.
CONFIG = '''# The fleet tp2.yaml serves, for two cards.
server:
  host: "::"
  port: 8000
  api-key-env: RADIANCE_API_KEY
memory:
  gpu-headroom-mib: 160
scheduler:
  load-timeout: 600s
models:
  # Qwen3.8-Flash-Next on both cards.
  flashnext:
    model: /models/qwen3.8-next-flash-iqr-v4.rad
    tp: 2
    max-num-seqs: 8   # trailing comment
    kv-cache-dtype: i8
    aliases: [qwen, 'flash next']
  translategemma:
    model: /models/translategemma.rad
    tp: 1
    override-chat-template: /chat-templates/gemma3.jinja
    chat-template-kwargs: "@/chat-templates/kwargs.json"
  inline:
    model: /models/x.rad
    chat-template-kwargs: '{"enable_thinking": false}'
'''

# The compose file in the shape of deploy/compose/tp2.yaml.
COMPOSE = '''name: radiance-tp2
configs:
  radiance:
    file: ./tp2.radiance.yaml
services:
  radiance:
    image: ${RADIANCE_IMAGE:-stilldeadcode/radiance:latest}
    init: true
    user: "${RADIANCE_UID:-1000}:${RADIANCE_GID:-1000}"
    devices:
      - /dev/kfd
      - /dev/dri
    environment:
      RADIANCE_API_KEY: ${RADIANCE_API_KEY:?set RADIANCE_API_KEY in .env}
    volumes:
      - ${RADIANCE_MODELS:?set RADIANCE_MODELS in .env}:/models:ro
    configs:
      - source: radiance
        target: /etc/radiance/radiance.yaml
    command: --config /etc/radiance/radiance.yaml
    healthcheck:
      test: ["CMD", "busybox", "wget", "-q"]
'''


class ProcessTests(unittest.TestCase):
    def setUp(self):
        self.sys = FakeSys()
        self.addCleanup(self.sys.cleanup)

    def process(self, pid, args, cgroup=''):
        self.sys.write(f'{pid}/cmdline', '\0'.join(args) + '\0')
        self.sys.write(f'{pid}/cgroup', cgroup)

    def build(self):
        return host_process.build_values(self.sys.root, radiance_host.find_engine(self.sys.root))

    def test_finds_the_engine_redacts_secrets_and_reads_the_container(self):
        container = 'a' * 12 + 'b' * 52
        self.process(10, ['python3', '-m', 'illuminate'])
        self.process(20, ['nginx', '--config', '/etc/nginx.conf'])
        self.process(31, ['radiance', 'serve', '--config', '/etc/radiance/radiance.yaml', '--api-key', 'hunter2',
                          '--hf-token=abc', '--port', '8000'], f'0::/system.slice/docker-{container}.scope\n')
        self.process(40, ['radiance', 'serve', '--config=/etc/radiance/other.yaml'])
        self.process(41, ['radiance', '--config'])  # no value: not a usable --config option
        self.sys.write('self/cmdline', 'ignored')
        self.sys.write('5/status', 'process without cmdline: it ended, or it is a kernel thread')
        self.assertEqual(self.build(), {
            'engine.cmdline': f'radiance serve --config /etc/radiance/radiance.yaml --api-key {H("hunter2")} '
                              f'--hf-token={H("abc")} --port 8000',
            'engine.container': 'aaaaaaaaaaaa'})

    def test_skips_the_init_wrapper_that_docker_starts_before_the_engine(self):
        # The server's process list (2026-12-19): docker-init's command line ends with the engine's.
        cgroup = f'0::/system.slice/docker-{"c" * 64}.scope\n'
        self.process(2790663, ['/sbin/docker-init', '--', 'radiance', '--config', '/etc/radiance/radiance.yaml'], cgroup)
        self.process(2790676, ['radiance', '--config', '/etc/radiance/radiance.yaml'], cgroup)
        self.assertEqual(radiance_host.find_engine(self.sys.root)[0], 2790676)
        self.assertEqual(self.build(),
                         {'engine.cmdline': 'radiance --config /etc/radiance/radiance.yaml', 'engine.container': 'c' * 12})

    def test_no_engine_process_and_host_process_without_container(self):
        self.assertIsNone(radiance_host.find_engine(self.sys.root))
        self.assertEqual(self.build(), {})
        self.process(7, ['/opt/radiance/bin/server', '--config=radiance.yaml'], '0::/user.slice\n')
        self.assertEqual(self.build(), {'engine.cmdline': '/opt/radiance/bin/server --config=radiance.yaml'})
        os.remove(os.path.join(self.sys.root, '7/cgroup'))  # the process ended between the two reads
        self.assertEqual(self.build(), {'engine.cmdline': '/opt/radiance/bin/server --config=radiance.yaml'})


class MountTests(unittest.TestCase):
    ENGINE = files.parse_mountinfo(
        '1500 1400 0:200 / / rw,relatime master:1 - overlay overlay rw,lowerdir=/x\n'
        '1510 1500 253:0 /home/morghan/radiance-compose/tp2.radiance.yaml /etc/radiance/radiance.yaml ro - ext4 /dev/dm-0 rw\n'
        '1511 1500 253:0 /home/morghan/chat\\040templates /chat-templates ro,relatime - ext4 /dev/dm-0 rw\n'
        '1512 1500 253:1 /morghan/models /models ro - ext4 /dev/sdb1 rw\n'
        '1513 1500 0:99 / /dev/shm rw - tmpfs shm rw\n'
        'short line\n')

    def test_maps_file_and_folder_mounts_to_host_paths(self):
        host = files.parse_mountinfo('25 1 253:0 / / rw,relatime shared:1 - ext4 /dev/dm-0 rw\n'
                                           '30 25 253:1 / /home rw - ext4 /dev/sdb1 rw\n'
                                           '31 30 253:0 /home /home ro - ext4 /dev/dm-0 rw\n')
        path = lambda p: files.host_path(p, self.ENGINE, host)  # noqa: E731
        self.assertEqual(path('/etc/radiance/radiance.yaml'), '/home/morghan/radiance-compose/tp2.radiance.yaml')
        self.assertEqual(path('/chat-templates/gemma3.jinja'), '/home/morghan/chat templates/gemma3.jinja')
        self.assertEqual(path('/chat-templates'), '/home/morghan/chat templates')
        self.assertEqual(path('/models/a.rad'), '/home/morghan/models/a.rad')  # a separate /home file system
        self.assertIsNone(path('/usr/share/template.jinja'))  # inside the image
        self.assertIsNone(path('/dev/shm/x'))  # no host mount of that device
        self.assertIsNone(path('/chat-templatesX/a'))


class YamlTests(unittest.TestCase):
    def test_reads_engine_and_compose_files(self):
        doc = miniyaml.parse_yaml(CONFIG)
        self.assertEqual(doc['server'], {'host': '::', 'port': 8000, 'api-key-env': 'RADIANCE_API_KEY'})
        self.assertEqual(doc['models']['flashnext']['max-num-seqs'], 8)
        self.assertEqual(doc['models']['flashnext']['aliases'], ['qwen', 'flash next'])
        self.assertEqual(doc['scheduler']['load-timeout'], '600s')
        compose = miniyaml.parse_yaml(COMPOSE)
        service = compose['services']['radiance']
        self.assertEqual(service['devices'], ['/dev/kfd', '/dev/dri'])
        self.assertEqual(service['configs'], [{'source': 'radiance', 'target': '/etc/radiance/radiance.yaml'}])
        self.assertEqual(service['volumes'], ['${RADIANCE_MODELS:?set RADIANCE_MODELS in .env}:/models:ro'])
        self.assertEqual(service['healthcheck']['test'], ['CMD', 'busybox', 'wget', '-q'])
        self.assertIs(service['init'], True)

    def test_scalars_and_list_shapes(self):
        doc = miniyaml.parse_yaml('a: ~\nb: 1.5e3\nc: false\nd: []\ne: {x: 1}\nf: [[1]]\ng: "q\\"uote"\n'
                                     "h: 'it''s'\ni:\n- 1\n-\n  - nested\nj:\nk: x#not-a-comment\n'l': 2\n")
        self.assertEqual(doc, {'a': None, 'b': 1500.0, 'c': False, 'd': [], 'e': '{x: 1}', 'f': '[[1]]', 'g': 'q"uote',
                               'h': "it's", 'i': [1, ['nested']], 'j': None, 'k': 'x#not-a-comment', 'l': 2})
        self.assertEqual(miniyaml.parse_yaml('# only a comment\n'), {})

    def test_refuses_what_it_cannot_read_right(self):
        for text in ('a: |\n  text\n', 'a: &anchor 1\n', 'a: !tag 1\n', '---\na: 1\n', 'a:\n\t b: 1\n', '- 1\n',
                     'a: 1\n  b: 2\n', 'just text\n', 'a:\n  b: 1\n c: 2\n', '? complex\n'):
            with self.assertRaises(ValueError, msg=text):
                miniyaml.parse_yaml(text)

    def test_secret_names_in_every_common_spelling(self):
        for name in ('api-key', 'api_keys', 'apiKey', 'apikey', 'API_KEY', 'tokens', 'hf-token', 'accessToken',
                     'password', 'db_passwd', 'client-secret', 'credentials', 'Authorization', 'auth', 'cookie',
                     'private_key', 'api-key-env', 'bearer'):
            self.assertTrue(redact.is_secret(name), name)
        # Real engine settings that must stay readable.
        for name in ('max-num-batched-tokens', 'num-speculative-tokens', 'max-num-seqs', 'kv-cache-dtype', 'author',
                     'tp', 'tokenizer', 'prefix-cache-mib', 'load-timeout'):
            self.assertFalse(redact.is_secret(name), name)

    def test_command_lines_use_the_same_secret_names(self):
        self.assertEqual(redact.redact_args(['radiance', '--apikey', 'sk-1', '--auth-header=Bearer x',
                                                  '--max-num-batched-tokens', '2048', '--port', '8000']),
                         ['radiance', '--apikey', H('sk-1'), '--auth-header=' + H('Bearer x'),
                          '--max-num-batched-tokens', '2048', '--port', '8000'])

    def test_secrets_inside_lists_and_blocks_are_redacted(self):
        doc = {'servers': [{'api_key': 'sk-X', 'port': 1}, ['tokens', {'secret': 's'}]], 'plain': [1, 2]}
        self.assertEqual(redact.flatten(doc, 'config'),
                         {'config.servers': [{'api_key': H('sk-X'), 'port': 1}, ['tokens', {'secret': H('s')}]],
                          'config.plain': [1, 2]})
        text = ('auth:\n  value: sk-X\n  other: y\nport: 1\napi_keys:\n- sk-A\n- sk-B\nmodels:\n'
                '  m:\n    token:\n      nested: sk-C\n    tp: 2\n')
        self.assertEqual(redact.redact_text(text),
                         f'auth:\n  {H("value: sk-X")}\n  {H("other: y")}\nport: 1\napi_keys:\n- {H("sk-A")}\n- {H("sk-B")}\n'
                         f'models:\n  m:\n    token:\n      {H("nested: sk-C")}\n    tp: 2\n')

    def test_a_secret_shows_only_as_a_short_hash_that_changes_with_it(self):
        self.assertEqual(H('sk-1'), H('sk-1'))
        self.assertNotEqual(H('sk-1'), H('sk-2'))
        self.assertRegex(H('sk-1'), r'^\[sha256:[0-9a-f]{12}\]$')
        self.assertNotIn('sk-1', H('sk-1'))
        self.assertEqual(H(['a', 1]), H(['a', 1]))  # a secret that is a list or a mapping

    def test_flatten_and_redact(self):
        self.assertEqual(redact.flatten({'server': {'api-key-env': 'X', 'port': 8000}, 'l': [1]}, 'config'),
                         {'config.server.api-key-env': H('X'), 'config.server.port': 8000, 'config.l': [1]})
        self.assertEqual(redact.redact_text('server:\n  api-key: sk-123  # note\n  port: 8000\n  - token: abc'),
                         f'server:\n  api-key: {H("sk-123")}\n  port: 8000\n  - token: {H("abc")}')


class EngineConfigTests(unittest.TestCase):
    """A fake host: the engine process, its mounts, and the compose folder under a temporary root."""

    def setUp(self):
        self.sys = FakeSys()
        self.addCleanup(self.sys.cleanup)
        root = self.sys.root
        self.proc = os.path.join(root, 'proc')
        self.sys.write('proc/77/cmdline', 'radiance\0--config\0/etc/radiance/radiance.yaml\0')
        self.sys.write('proc/77/mountinfo',
                       '1 0 0:1 / / rw - overlay overlay rw\n'
                       '2 1 8:1 /compose/tp2.radiance.yaml /etc/radiance/radiance.yaml ro - ext4 /dev/sda1 rw\n'
                       '3 1 8:1 /templates /chat-templates ro - ext4 /dev/sda1 rw\n')
        self.sys.write('proc/self/mountinfo', f'9 0 8:1 / {root} rw - ext4 /dev/sda1 rw\n')
        self.config = self.sys.write('compose/tp2.radiance.yaml', CONFIG)
        self.sys.write('compose/tp2.yaml', COMPOSE)
        self.sys.write('compose/tp1.yaml', COMPOSE.replace('tp2.radiance', 'tp1.radiance').replace('radiance:latest', 'one'))
        self.sys.write('compose/broken.yml', 'a: |\n  x\n')
        self.sys.write('compose/.env', 'RADIANCE_API_KEY=hunter2\nRADIANCE_IMAGE="me/radiance:fork"\n')
        self.sys.write('templates/gemma3.jinja', '{{ messages }}')
        self.sys.write('templates/kwargs.json', '{"high": "xhigh"}')
        self.engine = radiance_host.find_engine(self.proc)

    def read(self, override=None, engine=...):
        return radiance_host.engine_config(self.proc, self.engine if engine is ... else engine, override)

    def test_reads_config_templates_and_image(self):
        values, files, warnings = self.read()
        self.assertEqual(warnings, [])
        self.assertEqual(values['config.file'], self.config)
        # The hash of the redacted text: a hash of the original would let someone test guesses of a key.
        self.assertEqual(values['config.sha256'], redact.digest(redact.redact_text(CONFIG)))
        self.assertEqual(values['config.server.api-key-env'], H('RADIANCE_API_KEY'))
        self.assertEqual(values['config.models.flashnext.tp'], 2)
        self.assertEqual(values['config.models.translategemma.override-chat-template_sha256'],
                         redact.digest('{{ messages }}'))
        self.assertEqual(values['config.models.translategemma.chat-template-kwargs_sha256'],
                         redact.digest('{"high": "xhigh"}'))
        self.assertNotIn('config.models.inline.chat-template-kwargs_sha256', values)
        self.assertEqual(values['engine.image'], 'me/radiance:fork')
        self.assertEqual(values['engine.compose_file'], os.path.join(self.sys.root, 'compose/tp2.yaml'))
        self.assertEqual([os.path.basename(p) for p, _ in files], ['tp2.radiance.yaml', 'gemma3.jinja', 'kwargs.json'])
        self.assertIn('api-key-env: ' + H('RADIANCE_API_KEY'), files[0][1])
        self.assertNotIn('hunter2', repr(values) + repr(files))

    def test_without_a_mount_the_engines_own_file_system_and_dockers_record_give_the_files_and_image(self):
        container = 'e' * 64
        self.sys.write('proc/self/mountinfo', '9 0 8:2 / /elsewhere rw - ext4 /dev/sdb1 rw\n')  # the host path is not visible
        self.sys.write('proc/77/root/etc/radiance/radiance.yaml', CONFIG)
        self.sys.write('proc/77/root/chat-templates/gemma3.jinja', '{{ messages }}')
        self.sys.write('proc/77/root/chat-templates/kwargs.json', '{"high": "xhigh"}')
        self.sys.write('proc/77/cgroup', f'0::/system.slice/docker-{container}.scope\n')
        self.sys.write(f'proc/1/root/var/lib/docker/containers/{container}/config.v2.json', json.dumps({'Config': {
            'Image': 'me/radiance:fork', 'Labels': {'com.docker.compose.project.config_files': '/srv/tp2.yaml,/srv/x.yaml'}}}))
        values, files, warnings = self.read()
        self.assertEqual(warnings, [])
        self.assertEqual(values['config.file'], '/etc/radiance/radiance.yaml')  # the path the engine knows
        self.assertEqual(values['config.models.translategemma.override-chat-template_sha256'],
                         redact.digest('{{ messages }}'))
        self.assertEqual([p for p, _ in files], ['/etc/radiance/radiance.yaml', '/chat-templates/gemma3.jinja',
                                                 '/chat-templates/kwargs.json'])
        self.assertEqual((values['engine.image'], values['engine.compose_file']), ('me/radiance:fork', '/srv/tp2.yaml'))
        for record in ('{broken', '{"Config": null}', '[]'):
            self.sys.write(f'proc/1/root/var/lib/docker/containers/{container}/config.v2.json', record)
            self.assertNotIn('engine.image', self.read()[0])  # no usable record: no image, and no failure
        self.sys.write('proc/77/cgroup', '0::/user.slice\n')
        self.assertNotIn('engine.image', self.read()[0])

    def test_a_mounted_host_file_that_is_gone_fails_loudly(self):
        os.remove(self.config)
        with self.assertRaises(OSError):
            self.read()

    def test_image_default_without_env_line_and_no_compose(self):
        self.sys.write('compose/.env', 'RADIANCE_API_KEY=hunter2\n')
        self.assertEqual(self.read()[0]['engine.image'], 'stilldeadcode/radiance:latest')
        os.remove(os.path.join(self.sys.root, 'compose/.env'))
        self.assertEqual(self.read()[0]['engine.image'], 'stilldeadcode/radiance:latest')
        os.remove(os.path.join(self.sys.root, 'compose/tp2.yaml'))
        self.assertNotIn('engine.image', self.read()[0])

    def test_override_problems_and_unreadable_yaml(self):
        other = self.sys.write('elsewhere/radiance.yaml', 'models:\n  m:\n    override-chat-template: relative.jinja\n')
        values, files, warnings = self.read(override=other, engine=None)
        self.assertEqual((values['config.file'], len(files)), (other, 1))
        self.assertEqual(warnings, ['config.models.m.override-chat-template: cannot find relative.jinja on the host'])
        self.sys.write('elsewhere/radiance.yaml', 'models: |\n  text\n')
        values, files, warnings = self.read(override=other, engine=None)
        # A file the reader cannot parse (perhaps half saved) changes no setting: the log would
        # otherwise mark every config key as gone and log them all again after the next save.
        self.assertEqual((values, len(files)), ({}, 1))
        self.assertIn('only its text is kept', warnings[0])
        self.assertEqual(self.read(engine=None), ({}, [], []))

    def test_missing_mounts_and_template_files(self):
        os.remove(os.path.join(self.sys.root, 'templates/kwargs.json'))
        warnings = self.read()[2]
        self.assertEqual(len(warnings), 1)
        self.assertIn('kwargs.json', warnings[0])
        self.sys.write('proc/77/mountinfo', '1 0 0:1 / / rw - overlay overlay rw\n')
        self.assertEqual(self.read(), ({}, [], ['/etc/radiance/radiance.yaml is not a bind mount of a host file']))
        os.remove(os.path.join(self.proc, '77/mountinfo'))
        values, _, warnings = self.read()
        self.assertEqual(values, {})
        self.assertIn('engine mounts', warnings[0])

    def test_large_files_are_refused(self):
        self.sys.write('compose/tp2.radiance.yaml', 'a: 1\n' * (files.MAX_FILE_BYTES // 5 + 1))
        with self.assertRaises(ValueError):
            self.read()


BASALT_CONFIG = '{"model": "/models/q.basalt", "port": 8080, "api_key": "hunter2", "gpus": [0, 1], "limits": {"slots": 4}}'
PRESET = '[*]\nctx-size = 8192\n\n[big]\nmodel = /m/big.gguf\nhf-token = hunter2\nn-gpu-layers = 99\n'


class ServerHostTests(unittest.TestCase):
    """Servers other than Radiance: the process, its environment and its configuration file."""

    def setUp(self):
        self.sys = FakeSys()
        self.addCleanup(self.sys.cleanup)
        self.proc = os.path.join(self.sys.root, 'proc')

    def process(self, pid, args, environ=None):
        self.sys.write(f'proc/{pid}/cmdline', '\0'.join(args) + '\0')
        if environ is not None:
            self.sys.write(f'proc/{pid}/environ', '\0'.join(f'{k}={v}' for k, v in environ.items()) + '\0')

    def test_finds_a_process_by_its_match_and_prefers_the_port(self):
        match = lambda args: os.path.basename(args[0]) == 'llama-server'  # noqa: E731
        self.process(5, ['llama-server', '--port', '9931'])
        self.process(6, ['llama-server', '--port=9932'])
        self.process(7, ['bash', '-c', 'llama-server'])
        self.assertEqual(host_process.find_process(match, 9932, self.proc)[0], 6)
        self.assertEqual(host_process.find_process(match, 1, self.proc)[0], 5)  # no port fits: the first one
        self.assertEqual(host_process.find_process(match, None, self.proc)[0], 5)
        self.assertIsNone(host_process.find_process(lambda args: False, None, self.proc))

    def test_environment_variables_by_prefix_with_secret_names_hidden(self):
        self.process(5, ['ollama', 'serve'], {'OLLAMA_NUM_PARALLEL': '4', 'OLLAMA_API_KEY': 'hunter2', 'HOME': '/root'})
        process = (5, ['ollama', 'serve'])
        self.assertEqual(host_process.env_values(self.proc, process, ('OLLAMA_',)),
                         {'env.OLLAMA_NUM_PARALLEL': '4', 'env.OLLAMA_API_KEY': H('hunter2')})
        self.assertEqual(host_process.env_values(self.proc, process, ()), {})
        self.assertEqual(host_process.env_values(self.proc, None, ('OLLAMA_',)), {})
        with self.assertRaises(OSError):  # another user's process, or one that ended
            host_process.env_values(self.proc, (99, []), ('OLLAMA_',))

    def test_json_config_in_docker_is_redacted_and_flattened(self):
        self.process(8, ['basalt', 'serve', '--config', '/data/basalt_config.json'])
        self.sys.write('proc/8/mountinfo', '1 0 0:1 / / rw - overlay overlay rw\n'
                       '2 1 8:1 /srv/basalt/basalt_config.json /data/basalt_config.json ro - ext4 /dev/sda1 rw\n')
        self.sys.write('proc/self/mountinfo', f'9 0 8:1 / {self.sys.root} rw - ext4 /dev/sda1 rw\n')
        path = self.sys.write('srv/basalt/basalt_config.json', BASALT_CONFIG)
        process = host_process.find_process(lambda a: a[0] == 'basalt', None, self.proc)
        values, files, warnings = configs.server_config(self.proc, process, '--config', 'json')
        self.assertEqual(warnings, [])
        self.assertEqual(values['config.file'], path)
        self.assertEqual((values['config.limits.slots'], values['config.gpus'], values['config.api_key']),
                         (4, [0, 1], H('hunter2')))
        self.assertEqual(values['config.sha256'], redact.digest(files[0][1]))
        self.assertEqual(files[0][0], path)
        self.assertIn(f'"api_key": "{H("hunter2")}"', files[0][1])
        self.assertNotIn('hunter2', repr(values) + repr(files))

    def test_a_server_outside_docker_gives_its_own_path_and_a_relative_path_counts_from_its_folder(self):
        folder = os.path.join(self.sys.root, 'basalt')
        config = self.sys.write('basalt/c.json', BASALT_CONFIG)
        self.process(8, ['basalt', 'serve', f'--config={config}'])
        values = configs.server_config(self.proc, (8, ['basalt', f'--config={config}']), '--config', 'json')[0]
        self.assertEqual(values['config.file'], config)
        os.symlink(folder, os.path.join(self.proc, '8', 'cwd'))
        values, _, warnings = configs.server_config(self.proc, (8, ['basalt', '--config', 'c.json']), '--config', 'json')
        self.assertEqual((values['config.file'], warnings), (config, []))

    def test_the_servers_own_file_system_needs_no_mount_and_no_host_path(self):
        self.sys.write('proc/9/root/etc/app/strata-q.json', '{"port": 8095}')
        self.sys.write('proc/9/root/etc/app/strata-q.shared-settings.json', '{"temperature": 0.6}')
        process = (9, ['server.py', '--config', '/etc/app/strata-q.json'])
        values, files, warnings = configs.server_config(
            self.proc, process, '--config', 'json', None, lambda p: [os.path.splitext(p)[0] + '.shared-settings.json'])
        self.assertEqual((values['config.file'], values['config.port'], values['config.shared.temperature'], warnings),
                         ('/etc/app/strata-q.json', 8095, 0.6, []))  # the path the server knows, not /proc/9/root/...
        self.assertEqual([p for p, _ in files], ['/etc/app/strata-q.json', '/etc/app/strata-q.shared-settings.json'])

    def test_ini_config_and_companion_files(self):
        preset = self.sys.write('m/presets.ini', PRESET)
        values, files, warnings = configs.server_config(
            self.proc, (3, ['llama-server', '--models-preset', preset]), '--models-preset', 'ini')
        self.assertEqual((values['config.big.n-gpu-layers'], values['config.*.ctx-size'], values['config.big.hf-token']),
                         ('99', '8192', H('hunter2')))
        self.assertIn('hf-token = ' + H('hunter2'), files[0][1])
        self.assertNotIn('hunter2', repr(values) + repr(files))
        shared = self.sys.write('s/strata-q.shared-settings.json', '{"temperature": 0.6, "token": "x"}')
        config = self.sys.write('s/strata-q.json', '{"port": 8095}')
        values, files, warnings = configs.server_config(
            self.proc, None, None, 'json', config, lambda p: [os.path.splitext(p)[0] + '.shared-settings.json',
                                                                os.path.join(self.sys.root, 'nope.json')])
        self.assertEqual((values['config.port'], values['config.shared.temperature'], values['config.shared.token']),
                         (8095, 0.6, H('x')))
        self.assertEqual([p for p, _ in files], [config, shared])
        self.assertEqual(warnings, [])

    def test_problems_are_warnings_and_the_log_keeps_its_values(self):
        self.assertEqual(configs.server_config(self.proc, None, '--config', 'json'), ({}, [], []))
        self.assertEqual(configs.server_config(self.proc, (3, ['x']), '--config', 'json'), ({}, [], []))
        values, files, warnings = configs.server_config(self.proc, (3, ['x', '--config', '/nowhere/c.json']),
                                                            '--config', 'json')
        self.assertEqual((values, files), ({}, []))
        self.assertIn('/nowhere/c.json is not a file', warnings[0])
        warnings = configs.server_config(self.proc, (3, ['x', '--config', 'rel.json']), '--config', 'json')[2]
        self.assertIn('rel.json is not a file', warnings[0])  # no cwd to count from
        for text in ('{half', '[1, 2]'):
            bad = self.sys.write('bad.json', text)
            values, files, warnings = configs.server_config(self.proc, None, None, 'json', bad)
            self.assertEqual((values, files, len(warnings)), ({}, [], 1))
        bad = self.sys.write('bad.ini', 'no section\n')
        self.assertEqual(configs.server_config(self.proc, None, None, 'ini', bad)[0], {})
        broken = self.sys.write('c.json', '{"a": 1}')
        self.sys.write('c.shared-settings.json', '{broken')
        values, files, warnings = configs.server_config(self.proc, None, None, 'json', broken,
                                                            lambda p: [p.replace('.json', '.shared-settings.json')])
        self.assertEqual((values['config.a'], len(files), len(warnings)), (1, 1, 1))


if __name__ == '__main__':
    unittest.main()
