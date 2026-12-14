import io
import json
import socket
import struct
import unittest
from unittest.mock import patch
import uuid

import qualify
import task_probe


def key():
    return str(uuid.uuid4())


def owner(uid):
    return dict(uid=uid, controller=True)


class Evidence(unittest.TestCase):
    def setUp(self):
        self.uid, self.job_id, self.pod_id = key(), key(), key()
        self.task = dict(metadata=dict(uid=self.uid), status=dict(phase='Succeeded', jobUID=self.job_id))
        self.job = dict(metadata=dict(uid=self.job_id, ownerReferences=[owner(self.uid)]), status=dict(succeeded=1))
        self.image = dict(reference='example.invalid/local@sha256:' + 'a' * 64)
        self.worker = dict(imageID=self.image['reference'], state=dict(terminated=dict(exitCode=0)))
        self.pod = dict(metadata=dict(uid=self.pod_id, ownerReferences=[owner(self.job_id)]),
                        status=dict(phase='Succeeded', containerStatuses=[self.worker]))

    def check(self):
        return task_probe.evidence(self.task, self.uid, [self.job], [self.pod], self.image)

    def test_single_chain_and_actual_digest(self):
        result = self.check()
        self.assertEqual([result[k] for k in ('task', 'job', 'pod')], [self.uid, self.job_id, self.pod_id])
        self.assertEqual(result['worker'], dict(image='sha256:' + 'a' * 64, exit=0))

    def test_replaced_task_and_wrong_job_are_refused(self):
        self.task['metadata']['uid'] = key()
        with self.assertRaisesRegex(ValueError, 'task'):
            self.check()
        self.task['metadata']['uid'] = self.uid
        self.task['status']['jobUID'] = key()
        with self.assertRaisesRegex(ValueError, 'job-uid'):
            self.check()

    def test_unrelated_or_noncontrolling_owners_are_refused(self):
        self.job['metadata']['ownerReferences'][0]['controller'] = False
        with self.assertRaisesRegex(ValueError, 'job-owner'):
            self.check()
        self.job['metadata']['ownerReferences'] = [owner(self.uid)]
        self.pod['metadata']['ownerReferences'] = [owner(key())]
        with self.assertRaisesRegex(ValueError, 'pod-owner'):
            self.check()

    def test_ambiguous_pods_are_refused(self):
        with self.assertRaisesRegex(ValueError, 'pod-owner'):
            task_probe.evidence(self.task, self.uid, [self.job], [self.pod, self.pod], self.image)

    def test_real_worker_exit_and_digest_take_precedence(self):
        self.worker['state']['terminated']['exitCode'] = 1
        with self.assertRaisesRegex(ValueError, 'exit-code'):
            self.check()
        self.worker['state']['terminated']['exitCode'] = 0
        self.worker['imageID'] = 'sha256:' + 'f' * 64
        with self.assertRaisesRegex(ValueError, 'image'):
            self.check()

    def test_task_status_without_a_finished_job_is_insufficient(self):
        self.job['status']['succeeded'] = 0
        with self.assertRaisesRegex(ValueError, 'job-result'):
            self.check()

    def test_different_command_cannot_pass(self):
        self.pod['spec'] = dict(containers=[dict(image=self.image['reference'], command=['true'])])
        probe = task_probe.Proof({}, [dict(name='session-loader', **self.image)], io.BytesIO())
        with (patch.object(probe, 'create', return_value=self.task) as create,
              patch.object(probe, 'get', side_effect=[self.task, dict(items=[self.job]), dict(items=[self.pod])])):
            with self.assertRaisesRegex(ValueError, 'command'):
                probe.compute()
            self.assertEqual(create.call_count, 1)
            self.assertEqual(create.call_args.args[0]['kind'], 'Task')

    def test_failed_task_is_not_resubmitted(self):
        self.task['status']['phase'] = 'Failed'
        probe = task_probe.Proof({}, [dict(name='session-loader', **self.image)], io.BytesIO())
        with (patch.object(probe, 'create', return_value=self.task) as create,
              patch.object(probe, 'get', return_value=self.task)):
            with self.assertRaisesRegex(ValueError, 'task-failed'):
                probe.compute()
            create.assert_called_once()

    def test_challenge_and_receipt_size(self):
        for raw in (b'E' + struct.pack('>I', 8192), b'Z', b'S' + struct.pack('>I', 6) + b'{}'):
            reader, writer = socket.socketpair()
            with reader, writer:
                writer.sendall(raw)
                writer.shutdown(socket.SHUT_WR)
                with self.assertRaises(ValueError):
                    qualify.receive(reader, {}, 0)
                self.assertEqual(writer.recv(1), b'T')

    def test_failure_receipt_does_not_set_success_time(self):
        result = dict(error='replaced')
        data = json.dumps(result).encode()
        reader, writer = socket.socketpair()
        with reader, writer:
            writer.sendall(b'E' + struct.pack('>I', len(data)) + data)
            record = {}
            self.assertEqual(qualify.receive(reader, record, 0), result)
            self.assertNotIn('first_s', record)
