import base64
import json
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import patch

from guest import build, k3s_host as host, lifecycle, lock
from guest.tests import test_lifecycle
from guest.tests.fixtures import encoded
from guest.tests.test_k3s_offline import k3s_inputs
from guest.tests.test_runtime import runtime_inputs


class K3sLifecycleTests(unittest.TestCase):
    def setup_guest(self, arch='arm64'):
        h = test_lifecycle.LifecycleTests('runTest')
        h.setUp()
        self.addCleanup(h.doCleanups)
        source = h.root / 'offline'
        source.mkdir()
        value, h.manifest, models, policy = k3s_inputs(source, arch)
        self.enterContext(patch.object(lock, 'k3s_policy', return_value=policy))
        self.enterContext(patch.object(lock, 'MODEL_IMAGES', models))
        runtime_inputs(source, value)
        h.overlay = h.root / 'os'
        build.stage_rootfs(value, source=source, out=h.overlay)
        h.bundle = h.overlay / 'opt/bridge/bundle'
        h.lock = lock.load_lock(h.bundle / 'inputs.json')
        self.enterContext(patch.object(lifecycle, 'BUNDLE', h.bundle))
        self.start = self.enterContext(patch.object(host, 'start'))
        self.nodes = self.enterContext(patch.object(host, 'inventory', return_value=[
            {'Id': h.node_id, 'State': {'Running': True, 'StartedAt': h.node_started}}]))
        self.wrong = False

        def execute(argv, **kwargs):
            if '--for=create' in argv:
                h.calls.append((argv, kwargs['env']))
                return ''
            if 'inspecti' in argv:
                h.calls.append((argv, kwargs['env']))
                ref = argv[-1]
                item = next(c for c in h.lock['components'] if c['repository'] + '@' + c['manifestDigest'] == ref)
                return json.dumps({'status': {'id': 'bad' if self.wrong else item['configDigest'], 'repoDigests': [ref]}})
            return h.execute(argv, **kwargs)
        self.enterContext(patch.object(lifecycle, 'execute', execute))
        return h

    def check_first_launch(self, arch):
        h = self.setup_guest(arch)
        self.assertFalse((h.overlay / 'usr/local/bin/kind').is_symlink())
        self.assertEqual((h.overlay / 'usr/local/bin/k3s').readlink(), Path('/opt/bridge/bundle/tools/k3s'))
        for name in ('k3s_host.py', 'k3s-versions.json'):
            self.assertTrue((h.overlay / 'opt/bridge/guest' / name).is_file())
        units = h.overlay / 'etc/systemd/system'
        self.assertNotIn('docker', (units / 'bridge-infrastructure.service').read_text())
        self.assertEqual((units / 'docker.service').readlink(), Path('/dev/null'))
        unit = (units / 'bridge-k3s.service').read_text()
        self.assertNotIn('coredns', unit)
        self.assertNotIn('disable-network-policy', unit)
        self.assertEqual(lifecycle.bootstrap(h.lock, h.state)['phase'], 'infrastructure-ready')
        self.start.assert_called_once()
        self.assertFalse(self.start.call_args.args[4])
        cmd = [a for a, _ in h.calls]
        self.assertFalse(any(a[0] in ('docker', 'kind') for a in cmd))
        self.assertTrue(all('DOCKER_HOST' not in e and 'KIND_CLUSTER' not in e for _, e in h.calls))
        self.assertTrue(all(e['KMX_CLUSTER_DESCRIPTOR'] == str(h.state / 'cluster.json') for _, e in h.calls))
        ctx = 'k3s-bridge-' + uuid.UUID(h.installation).hex
        kmx = ['kmx', '--context', ctx, 'cluster']
        addon = ['kubectl', '--context', ctx, '-n', 'kube-system', 'wait', '--for=create',
                 'deployment/coredns', '--timeout=90s']
        self.assertLess(cmd.index(addon), next(i for i, item in enumerate(cmd) if item[0] == 'kmx'))
        self.assertIn(kmx + ['up', '--step', 'cluster', '--offline-bundle', str(h.bundle),
                             '--credential-mount', 'copilot-v1'], cmd)
        install = kmx + ['orka', 'install', '--provider', '-', '--offline-bundle', str(h.bundle)]
        self.assertEqual(cmd.count(install), 1)
        self.assertEqual(sum(a[:2] == ['k3s', 'ctr'] and 'import' in a for a in cmd[:cmd.index(install)]), 7)
        self.assertEqual(sum(a[:2] == ['k3s', 'crictl'] and 'inspecti' in a for a in cmd[:cmd.index(install)]), 7)
        self.assertEqual((h.state / 'cluster.json').stat().st_mode & 0o777, 0o600)
        h.calls.clear()
        self.assertEqual(lifecycle.resume(h.lock, h.state)['phase'], 'infrastructure-ready')
        self.assertTrue(self.start.call_args.args[4])
        self.assertFalse(any('install' in a or 'import' in a for a, _ in h.calls))
        self.assertEqual(sum('inspecti' in a for a, _ in h.calls), 7)
        self.assertTrue(any('secrets' in a for a, _ in h.calls))

    def test_arm64(self):
        self.check_first_launch('arm64')

    def test_amd64(self):
        self.check_first_launch('amd64')

    def test_refuse_unready_node_before_kmx(self):
        h = self.setup_guest()
        self.nodes.side_effect = ValueError('node not ready')
        with self.assertRaisesRegex(ValueError, 'node not ready'):
            lifecycle.bootstrap(h.lock, h.state)
        self.assertFalse(any(a[0] == 'kmx' for a, _ in h.calls))
        with self.assertRaisesRegex(ValueError, 'uncertain'):
            lifecycle.bootstrap(h.lock, h.state)

    def test_ownership_saved_before_kmx(self):
        h = self.setup_guest()
        original = lifecycle.execute

        def fail(argv, **kwargs):
            if argv[0] == 'kmx':
                raise ValueError('kmx interrupted')
            return original(argv, **kwargs)

        with patch.object(lifecycle, 'execute', fail), self.assertRaisesRegex(ValueError, 'interrupted'):
            lifecycle.bootstrap(h.lock, h.state)
        self.assertEqual(json.loads((h.state / 'bootstrap.json').read_bytes())['nodeIds'], [h.node_id])
        self.assertEqual(lifecycle.resume(h.lock, h.state)['phase'], 'infrastructure-ready')
        self.assertTrue(self.start.call_args.args[4])

    def test_delayed_cri_visibility_does_not_repeat_import(self):
        h = self.setup_guest()
        env = {'KMX_CLUSTER_DESCRIPTOR': 'test'}
        with patch.object(lifecycle.time, 'sleep'), patch.object(lifecycle, 'exact_image', side_effect=[ValueError('pending'), None]) as check:
            lifecycle.import_image(env, h.node_id, 'controller', h.bundle, {})
        self.assertEqual(check.call_count, 2)
        self.assertEqual(sum('import' in a for a, _ in h.calls), 1)

    def test_refuse_replacement(self):
        h = self.setup_guest()
        lifecycle.bootstrap(h.lock, h.state)
        h.calls.clear()
        self.nodes.return_value[0]['Id'] = 'b' * 64
        with self.assertRaisesRegex(ValueError, 'replaced'):
            lifecycle.resume(h.lock, h.state)
        self.assertFalse(any(a[0] == 'kmx' for a, _ in h.calls))

    def test_no_recovery_over_uncertain_create(self):
        h = self.setup_guest()
        self.start.side_effect = ValueError('interrupted')
        with self.assertRaisesRegex(ValueError, 'interrupted'):
            lifecycle.bootstrap(h.lock, h.state)
        self.assertTrue((h.state / 'cluster-create.intent').is_file())
        with self.assertRaisesRegex(ValueError, 'uncertain'):
            lifecycle.bootstrap(h.lock, h.state)
        self.start.assert_called_once()

    def test_no_boot_over_bad_archive(self):
        h = self.setup_guest()
        next((h.bundle / 'k3s').glob('*.tar.zst')).write_bytes(b'wrong')
        with self.assertRaisesRegex(ValueError, 'checksum'):
            lifecycle.bootstrap(h.lock, h.state)
        self.start.assert_not_called()
        self.assertFalse(h.calls)

    def test_no_install_without_exact_images(self):
        h = self.setup_guest()
        self.wrong = True
        with self.assertRaisesRegex(ValueError, 'exact CRI'):
            lifecycle.bootstrap(h.lock, h.state)
        self.assertFalse(any('install' in a for a, _ in h.calls))
        self.assertEqual(json.loads((h.state / 'bootstrap.json').read_bytes())['phase'], 'cluster-ready')

    def test_no_missing_descriptor_on_resume(self):
        h = self.setup_guest()
        lifecycle.bootstrap(h.lock, h.state)
        (h.state / 'cluster.json').unlink()
        self.start.reset_mock()
        with self.assertRaisesRegex(ValueError, 'descriptor missing'):
            lifecycle.resume(h.lock, h.state)
        self.start.assert_not_called()


class HostBindingTests(unittest.TestCase):
    def test_package_filter_keeps_kind_and_drops_only_standalone_engines(self):
        for name in ('containerd', 'docker.io', 'runc'):
            self.assertTrue(build.include_package({}, name))
            self.assertFalse(build.include_package({'engine': 'k3s-host'}, name))
        for name in ('iptables', 'ca-certificates', 'kmod', 'udev', 'tini', 'python3'):
            self.assertTrue(build.include_package({'engine': 'k3s-host'}, name))

    def test_existing_authority_verified_before_server_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve()
            server = state / 'k3s/server'
            (server / 'tls').mkdir(parents=True)
            (server / 'db').mkdir()
            database = server / 'db/state.db'
            host.write_private(database, b'fixture')
            ca = server / 'tls/server-ca.crt'
            host.write_private(ca, b'authority')
            descriptor = lifecycle.cluster_descriptor(state, str(uuid.uuid4()), 'k3s-host')
            expected = {'current-context': descriptor['context'], 'clusters': [{'name': 'default',
                        'cluster': {'server': host.ENDPOINT,
                                    'certificate-authority-data': base64.b64encode(b'authority').decode()}}]}
            host.write_private(state / 'kubeconfig', encoded(expected))
            self.assertEqual(host.verify_state(state, descriptor), expected)
            host.write_private(ca, b'replaced')
            with self.assertRaisesRegex(ValueError, 'identity changed'):
                host.verify_state(state, descriptor)
            host.write_private(ca, b'authority')
            database.unlink()
            database.symlink_to(ca)
            with self.assertRaisesRegex(ValueError, 'redirected'):
                host.verify_state(state, descriptor)

    def test_exact_loopback_config_and_single_context(self):
        ca = b'synthetic authority'
        source = {'apiVersion': 'v1', 'kind': 'Config', 'current-context': 'default',
                  'clusters': [{'name': 'default', 'cluster': {'server': host.ENDPOINT,
                    'certificate-authority-data': base64.b64encode(ca).decode()}}],
                  'users': [{'name': 'default', 'user': {'client-certificate-data': 'fixture', 'client-key-data': 'fixture'}}],
                  'contexts': [{'name': 'default', 'context': {'cluster': 'default', 'user': 'default'}}]}
        result = json.loads(host.kubeconfig(encoded(source), 'selected', ca))
        self.assertEqual(result['current-context'], result['contexts'][0]['name'])
        self.assertEqual(result['current-context'], 'selected')
        for change in (lambda x: x['clusters'][0]['cluster'].update(server='https://example.invalid'),
                       lambda x: x['users'][0]['user'].update({'exec': {}}),
                       lambda x: x['clusters'][0]['cluster'].update({'insecure-skip-tls-verify': True}),
                       lambda x: x['contexts'].append(x['contexts'][0]),
                       lambda x: x['contexts'][0]['context'].update(user='someone-else')):
            bad = json.loads(encoded(source))
            change(bad)
            with self.assertRaises(ValueError):
                host.kubeconfig(encoded(bad), 'selected', ca)
        with self.assertRaises(ValueError):
            host.kubeconfig(encoded(source), 'selected', b'different authority')

    def test_observed_boot_and_node_must_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            machine = uuid.uuid4()
            boot = str(uuid.uuid4())
            descriptor = lifecycle.cluster_descriptor(root, str(machine), 'k3s-host')
            lifecycle.publish_cluster(root, descriptor)
            env = lifecycle.environment(root, descriptor)
            self.enterContext(patch.object(host, 'RUN', root))
            self.enterContext(patch.object(host, 'DATA', root))
            self.enterContext(patch.object(host, 'BOOT', root / 'boot_id'))
            host.write_private(root / 'boot_id', boot.encode())
            host.write_private(root / 'boot.json', encoded({'installationId': str(machine), 'hostUtc': 1234}))
            (root / 'server/tls').mkdir(parents=True)
            host.write_private(root / 'server/tls/server-ca.crt', b'fixture')
            node = {'metadata': {'name': descriptor['nodeName'], 'uid': str(uuid.uuid4())},
                    'status': {'nodeInfo': {'bootID': boot, 'machineID': machine.hex},
                               'conditions': [{'type': 'Ready', 'status': 'True'}]}}
            def run(*args, **kwargs):
                return encoded({'items': [node]})
            identity = host.inventory(run, env)[0]['Id']
            self.assertEqual(len(identity), 64)
            node['metadata']['uid'] = str(uuid.uuid4())
            self.assertNotEqual(identity, host.inventory(run, env)[0]['Id'])
            node['status']['nodeInfo']['machineID'] = uuid.uuid4().hex
            with self.assertRaisesRegex(ValueError, 'foreign'):
                host.inventory(run, env)
