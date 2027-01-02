import types
import unittest
from unittest.mock import patch

from illuminate import adapter
from illuminate.adapters.radiance import collector as engine
from illuminate.adapters.radiance import host as radiance_host
from illuminate.adapter import CAPABILITIES, Adapter
from illuminate.adapters.radiance import RadianceAdapter
from tests.test_radiance_collector import cfg
from illuminate.adapters.radiance import host_settings

FULL_HISTORY = {'t': [1.0], 'c': {'power0': [100]}, 'requests': [],
                'live': {'requests': [], 'kv_util': 0.1, 'experts': [], 'link': {}, 'cards': [], 'waiting': 0,
                         'draft_accept': 0.5}}


def fake_module(name, **members):
    module = types.ModuleType(f'illuminate.adapters.{name}')
    for key, value in members.items():
        value.__module__ = module.__name__
        setattr(module, key, value)
    return module


class RegistryTests(unittest.TestCase):
    def available_from(self, **modules):
        """available() with a fake adapters folder that holds these modules."""
        infos = [types.SimpleNamespace(name=name) for name in modules]
        with patch('pkgutil.iter_modules', return_value=infos), \
                patch('importlib.import_module', side_effect=lambda path: modules[path.rsplit('.', 1)[1]]):
            return adapter.available()

    def test_finds_the_radiance_adapter_in_the_folder(self):
        self.assertEqual(list(adapter.available()), ['basalt', 'llamacpp', 'ollama', 'radiance', 'strata'])
        self.assertIs(adapter.available()['radiance'], RadianceAdapter)

    def test_create_returns_the_adapter_for_a_type(self):
        created = adapter.create('radiance', cfg())
        self.assertIsInstance(created, RadianceAdapter)
        self.assertEqual(created.type, 'radiance')

    def test_unknown_type_names_the_known_ones(self):
        with self.assertRaisesRegex(ValueError, "unknown server type 'nope'; known types: basalt, llamacpp, ollama, radiance, strata"):
            adapter.create('nope', cfg())

    def test_a_new_module_adds_a_type_and_the_list_is_sorted(self):
        class Zed(Adapter):
            type = 'zed'

        class Alpha(Adapter):
            type = 'alpha'

        found = self.available_from(z=fake_module('z', Zed=Zed), a=fake_module('a', Alpha=Alpha))
        self.assertEqual(list(found), ['alpha', 'zed'])

    def test_skips_what_is_not_an_adapter_defined_in_the_module(self):
        class Typeless(Adapter):
            pass

        class Real(Adapter):
            type = 'real'

        module = fake_module('m', Real=Real, Typeless=Typeless)
        module.Imported = RadianceAdapter  # defined elsewhere: its own module lists it
        module.Base = Adapter
        module.number = 3
        self.assertEqual(self.available_from(m=module), {'real': Real})

    def test_two_adapters_with_one_type_are_an_error(self):
        class One(Adapter):
            type = 'same'

        class Two(Adapter):
            type = 'same'

        with self.assertRaisesRegex(ValueError, "two adapters have the type 'same'"):
            self.available_from(m=fake_module('m', One=One, Two=Two))

    def test_base_class_methods_are_abstract(self):
        with self.assertRaises(NotImplementedError):
            Adapter(None).probe()
        with self.assertRaises(NotImplementedError):
            Adapter(None).poll()
        with self.assertRaises(NotImplementedError):
            Adapter(None).start()

    def test_capabilities_have_no_duplicates(self):
        self.assertEqual(len(CAPABILITIES), len(set(CAPABILITIES)))


class ProbeTests(unittest.TestCase):
    def probe(self, history, found_engine=None, **env):
        with patch.object(engine, 'resident_models', return_value={'flashnext'}), \
                patch.object(engine, 'engine_status', return_value={}), \
                patch.object(engine, 'fetch_history', return_value=history), \
                patch.object(radiance_host, 'find_engine', return_value=found_engine):
            return adapter.create('radiance', cfg(**env)).probe()

    def test_full_engine_serves_every_reading(self):
        found = self.probe(FULL_HISTORY, found_engine=(1, ['x']))
        self.assertEqual(found, frozenset(CAPABILITIES))

    def test_minimal_engine_serves_only_models(self):
        self.assertEqual(self.probe({}), frozenset({'models'}))

    def test_each_reading_comes_from_its_own_field(self):
        self.assertEqual(self.probe({'t': [], 'c': {}}), frozenset({'models', 'samples'}))
        self.assertEqual(self.probe({'requests': []}), frozenset({'models', 'requests'}))
        self.assertEqual(self.probe({'live': {'requests': []}}), frozenset({'models', 'live_slots'}))
        self.assertEqual(self.probe({'live': {'kv_tokens_used': 1}}), frozenset({'models', 'kv'}))
        self.assertEqual(self.probe({'live': {'experts': []}}), frozenset({'models', 'experts'}))
        self.assertEqual(self.probe({'live': {'waiting': 0}}), frozenset({'models', 'queue'}))
        self.assertEqual(self.probe({'live': {'draft_accept': 1}}), frozenset({'models', 'speculation'}))

    def test_config_log_needs_the_engine_process_or_a_config_path(self):
        self.assertIn('config_log', self.probe({}, found_engine=(7, ['--config', 'a'])))
        self.assertIn('config_log', self.probe({}, engine_config_path='/etc/engine.yaml'))
        self.assertNotIn('config_log', self.probe({}))

    def test_probe_asks_about_a_model_the_engine_serves(self):
        with patch.object(engine, 'resident_models', return_value={'b', 'a', 'default'}), \
                patch.object(engine, 'engine_status', return_value={'models': [{'aliases': ['default']}]}), \
                patch.object(engine, 'fetch_history', return_value={'requests': []}) as fetch, \
                patch.object(radiance_host, 'find_engine', return_value=None):
            found = adapter.create('radiance', cfg()).probe()
        self.assertEqual(fetch.call_args.args[1], 'a')
        self.assertIn('requests', found)

    def test_with_none_loaded_probe_serves_only_models(self):
        with patch.object(engine, 'resident_models', return_value=set()), \
                patch.object(engine, 'engine_status', return_value={}), \
                patch.object(engine, 'fetch_history') as fetch:
            found = adapter.create('radiance', cfg()).probe()
        fetch.assert_not_called()
        self.assertEqual(found, frozenset({'models'}))

    def test_unreachable_engine_raises(self):
        with patch.object(engine, 'resident_models', side_effect=OSError('refused')):
            with self.assertRaises(OSError):
                adapter.create('radiance', cfg()).probe()


class StartTests(unittest.TestCase):
    def test_start_runs_both_collectors_in_daemon_threads(self):
        seen = []
        with patch.object(engine, 'collect_forever', lambda c: seen.append(('engine', c))), \
                patch.object(host_settings, 'collect_forever', lambda c: seen.append(('settings', c))):
            config = cfg()
            threads = adapter.create('radiance', config).start()
            for thread in threads:
                thread.join(2)
        self.assertTrue(all(t.daemon for t in threads))
        self.assertEqual(sorted(name for name, _ in seen), ['engine', 'settings'])
        self.assertTrue(all(c is config for _, c in seen))
