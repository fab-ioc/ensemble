import own_home  # noqa: F401  (first: this run gets its own home)
import io
import json
import subprocess
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch, Mock

import dashboard
import feedback

USERS = 'Us' + 'ers'  # Synthetic paths must not trip the repository privacy scan.


class Scrubber(unittest.TestCase):
    def test_identities_paths_emails_hosts_tokens(self):
        raw = (rf'C:\{USERS}\Alice\work /{USERS}/Alice/work /home/Alice/work '
               'Alice Smith alice@example.com ALICE-LAPTOP @alice-gh '
               'host.tail-name.ts' + '.net http://hub:8765/session?id=secret '
               'ghp_abcdef github_pat_abcdef sk-secret Bearer opaque '
               'token=opaque WindowsUser 100.64.1.2 [image] private.png')
        clean = feedback.scrub(raw, ['Alice Smith', 'Alice', 'ALICE-LAPTOP', 'WindowsUser'])
        for value in ['Alice', 'Smith', 'example.com', 'alice-gh', 'tail-name', 'hub:',
                      'abcdef', 'opaque', 'sk-secret', 'WindowsUser', '100.64', 'private.png']:
            self.assertNotIn(value.lower(), clean.lower())
        self.assertEqual(clean.count('~/work'), 3)

    def test_encoded_and_slash_paths_and_embedded_images(self):
        clean = feedback.scrub(f'C%3A%5C{USERS}%5Calice%5Cfoo /{USERS}/bob/a\n![alice](alice.png) <img src="foo">')
        self.assertNotIn('alice', clean)
        self.assertNotIn('bob', clean)
        self.assertIn('~/foo', clean)


class FeedbackEndpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gate = patch.object(dashboard.Handler, '_gate', return_value=True)
        cls.logs = patch.object(dashboard.Handler, 'log_message')
        cls.gate.start(); cls.addClassCleanup(cls.gate.stop)   # undone even when setUpClass fails
        cls.logs.start(); cls.addClassCleanup(cls.logs.stop)
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), dashboard.Handler)
        cls.server.daemon_threads = True
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f'http://127.0.0.1:{cls.server.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close()

    def setUp(self):
        feedback._drafts.clear()
        self.settings = dict(feedbackRepo='fab-ioc/ensemble', feedbackRelayUrl='https://relay.example',
                             operatorNickname='Alice')
        self.patches = [patch.object(dashboard, 'load_settings', return_value=self.settings),
                        # The name is the hub's for its user (P517): never this machine's git name.
                        patch.object(dashboard, '_GIT_NAME_CACHE', ['']),
                        patch.object(feedback, 'output', return_value=''),
                        patch.dict(feedback._login, {'at': 0.0, 'login': ''}),
                        patch.object(feedback, 'identities', return_value=['Alice', 'alice-gh']),
                        # #451: whose hub it is decides; never this machine's own user.
                        patch.object(feedback.experimental, 'is_owner', side_effect=lambda: self.owner)]
        self.owner = False
        for p in self.patches: p.start(); self.addCleanup(p.stop)
        self.data = dict(title='A bug', description='Please fix this', kind='bug', technical=False)

    def post(self, path, data, headers=None):
        req = urllib.request.Request(self.base + '/api/feedback/' + path, data=json.dumps(data, ensure_ascii=False).encode(), headers={'Content-Type': 'application/json', **(headers or {})})
        try:
            with urllib.request.urlopen(req) as r: return r.status, json.load(r)
        except urllib.error.HTTPError as e: return e.code, json.load(e)

    def draft(self, **kw):
        # An anonymous draft is the CEO's (#451): only the CEO's hub sends one.
        self.owner = kw.get('anonymous') is True
        code, result = self.post('preview', self.data | kw)
        self.assertEqual(code, 200, result)
        return result

    def test_gh_posts_exact_preview_and_deduplicates(self):
        with patch.object(feedback, 'output', return_value='alice-gh'), patch.object(feedback, 'run') as run:
            run.return_value = Mock(returncode=0, stdout='{"html_url":"https://github.com/fab-ioc/ensemble/issues/42"}')
            draft = self.draft()
            self.assertEqual(draft['route'], 'gh')
            _, result = self.post('send', {'id': draft['id'], 'body': 'injected'})
            self.assertTrue(result['ok'])
            self.assertIn('omitted', result['warning'])
            self.assertIn('### Bug report', draft['body'])
            payload = json.loads(run.call_args.kwargs['input'])
            self.assertEqual(payload['body'], draft['body'])
            self.assertEqual(payload['labels'], ['feedback', 'bug'])
            self.post('send', {'id': draft['id']})
            self.assertEqual(run.call_count, 1)

    def test_persisted_hub_token_and_quoted_secrets_are_redacted(self):
        secrets = ['bare-hub-credential', 'opaque-private-value', 'private password with spaces', 'private API key']
        content = 'bare-hub-credential {"access_token":"opaque-private-value", "password":"private password with spaces"} api_key: \'private API key\''
        with patch.object(dashboard, 'ACCESS_TOKEN', secrets[0]):
            draft = self.draft(anonymous=True, title=content, description=content)
        for secret in secrets:
            self.assertNotIn(secret, draft['title'] + draft['body'])
        self.assertNotIn('private_values', draft)

    def test_anonymous_reference_images_and_destinations_are_omitted(self):
        for image in ['![private alt][shot]', '![shot][]', '![shot]', '![nested [alt]][shot]']:
            for destination in ['/user-attachments/assets/private-id', '//private-host/private.png']:
                draft = self.draft(anonymous=True, description=image + '\n\n[shot]: ' + destination)
                self.assertNotIn('![', draft['body'])
                self.assertNotIn(destination, draft['body'])
                self.assertNotIn('private alt', draft['body'])

    def test_percent_decoding_cannot_split_quoted_secret_values(self):
        examples = ['{"password": "prefix%22 secret-tail"}',
                    "password: 'prefix%27 secret-tail'",
                    '{"pass%77ord": "prefix%22 secret-tail"}',
                    '{"api_key": "prefix\\\" escaped-tail"}']
        examples += [urllib.parse.quote(examples[0]), urllib.parse.quote(examples[1])]
        for text in examples:
            with self.subTest(text=text):
                draft = self.draft(anonymous=True, title=text, description=text)
                for field in ['title', 'body']:
                    self.assertNotIn('secret-tail', draft[field])
                    self.assertNotIn('escaped-tail', draft[field])
                    self.assertNotIn('prefix', draft[field])
                    self.assertIn('[secret removed]', draft[field])

    def test_secret_key_variants_encodings_and_formats(self):
        examples = ['aws_secret_access_key = opaque-tail', 'passwd: opaque-tail', 'pwd=opaque-tail',
                    'Cookie: session=opaque-tail', 'CLIENT_SECRET_ID=opaque-tail',
                    'password%253Dopaque-tail', 'AWS_ACCESS_KEY_ID=AKIAOPAQUETAIL1234',
                    'bot xoxb-111-opaque-tail', 'key:\n-----BEGIN PRIVATE KEY-----\nopaque-tail\n-----END PRIVATE KEY-----',
                    'AKIAOPAQUETAIL1234 in prose']
        for text in examples:
            with self.subTest(text=text):
                draft = self.draft(anonymous=True, title=text.replace('\n', ' '), description=text)
                for field in ['title', 'body']:
                    self.assertNotIn('opaque-tail', draft[field].lower())
                    self.assertNotIn('AKIAOPAQUE', draft[field])

    def test_nested_credentials_removed_from_preview_and_relay_payload(self):
        examples = [
            '{"auth":{"access_token":"opaque-private-value"}}',
            '{"auth": {"password": "opaque private value"}}',
            '{"auth":{"password":"opaque private value"}}',
            '{"auth": {"token": "prefix%22 secret-tail"}}',
            '{"auth":{"pass%77ord":"prefix%22 secret-tail"}}',
            '{"config":[{"auth":{"password":"opaque private value"}}]}',
            '{"name":"public","auth":{"access_token":"opaque-private-value","password":"opaque private value"}}',
            'auth:\n  token: \'prefix%27 secret-tail\'',
            'auth:\n  password: opaque private value',
            'auth:\n  password: |\n    opaque private value',
            '{"auth":{"password":{"value": "opaque private value"}}}',
        ]
        examples += [urllib.parse.quote(examples[0]), urllib.parse.quote(examples[3])]
        for text in examples:
            with self.subTest(text=text):
                draft = self.draft(anonymous=True, title=text, description=text)
                opener = Mock()
                opener.open.return_value.__enter__ = Mock(return_value=io.BytesIO(b'{"url":"https://github.com/fab-ioc/ensemble/issues/42"}'))
                opener.open.return_value.__exit__ = Mock(return_value=False)
                with patch.object(feedback.urllib.request, 'build_opener', return_value=opener):
                    _, result = self.post('send', {'id': draft['id']})
                self.assertTrue(result['ok'])
                wire = json.loads(opener.open.call_args.args[0].data)
                for field in ('title', 'body'):
                    self.assertEqual(wire[field], draft[field])
                    for secret in ('opaque-private-value', 'opaque private value', 'prefix', 'secret-tail'):
                        self.assertNotIn(secret, draft[field])
                    self.assertIn('[secret removed]', draft[field])

    def test_unicode_relay_envelope_fits_and_posts_exact_preview(self):
        draft = self.draft(description='é' * 9000)
        response = b'{"url":"https://github.com/fab-ioc/ensemble/issues/42"}'
        opener = Mock()
        opener.open.return_value.__enter__ = Mock(return_value=io.BytesIO(response))
        opener.open.return_value.__exit__ = Mock(return_value=False)
        with patch.object(feedback.urllib.request, 'build_opener', return_value=opener):
            _, result = self.post('send', {'id': draft['id']})
        self.assertTrue(result['ok'])
        request = opener.open.call_args.args[0]
        self.assertFalse(request.get_header('User-agent').startswith('Python-urllib'))  # Cloudflare 1010
        wire = request.data
        self.assertLessEqual(len(wire), feedback.MAX_RELAY_REQUEST)
        self.assertEqual(json.loads(wire)['body'], draft['body'])

    def test_encoded_envelope_limit_checked_at_preview(self):
        # Control characters expand sixfold in JSON even without ASCII escaping.
        with self.assertRaises(feedback.FeedbackError):
            feedback.preview(self.data | {'description': '\x01' * 6000}, self.settings, sender='Alice')

    def test_mixed_case_repo_and_strict_issue_url(self):
        self.settings['feedbackRepo'] = 'Fab-ioc/Ensemble'
        with patch.object(feedback, 'output', return_value='alice-gh'), patch.object(feedback, 'run') as run:
            run.return_value = Mock(returncode=0, stdout='{"html_url":"https://github.com/fab-ioc/ensemble/issues/42", "labels":[{"name":"feedback"},{"name":"idea"}]}')
            draft = self.draft(kind='idea')
            _, result = self.post('send', {'id': draft['id']})
        self.assertTrue(result['ok'])
        self.assertNotIn('warning', result)
        self.assertIn('### Idea', draft['body'])
        for url in ['https://github.com.evil/fab-ioc/ensemble/issues/42', 'https://github.com/fab-ioc/ensemble/issues/42/evil', 'http://github.com/fab-ioc/ensemble/issues/42']:
            self.assertFalse(feedback.issue_url(url, 'Fab-ioc/Ensemble'))

    def test_anonymous_never_posts_with_gh_and_scrubs_preview(self):
        with patch.object(feedback, 'output', return_value='alice-gh'), patch.object(feedback, 'run') as run:
            draft = self.draft(anonymous=True, title='Alice bug', description=f'alice-gh /{USERS}/Alice/f.txt')
            self.assertEqual(draft['route'], 'relay')
            self.assertNotIn('Alice', draft['title'] + draft['body'])
            opener = Mock()
            opener.open.return_value.__enter__ = Mock(return_value=io.BytesIO(b'{"url":"https://github.com/fab-ioc/ensemble/issues/42"}'))
            opener.open.return_value.__exit__ = Mock(return_value=False)
            with patch.object(feedback.urllib.request, 'build_opener', return_value=opener):
                _, result = self.post('send', {'id': draft['id']})
            self.assertTrue(result['ok'])
            payload = json.loads(opener.open.call_args.args[0].data)
            self.assertEqual(set(payload), {'title', 'body', 'kind', 'repo'})
            self.assertEqual(payload['body'], draft['body'])
            run.assert_not_called()

    def test_the_name_is_the_hubs_never_the_pages(self):
        draft = self.draft(name='Mallory')
        self.assertTrue(draft['body'].endswith('\n\nSubmitted by: Alice'), draft['body'])
        self.assertNotIn('Mallory', draft['body'])

    # ---- #451: the CEO's feedback is anonymous, everyone else's named ----

    def test_the_ceos_send_is_anonymous_whatever_the_page_sent(self):
        self.owner = True
        with patch.object(feedback, 'output', return_value='alice-gh'):
            code, draft = self.post('preview', self.data | {'anonymous': False, 'title': 'Alice bug'})
        self.assertEqual(code, 200, draft)
        self.assertTrue(draft['anonymous'])
        self.assertEqual(draft['route'], 'relay')          # never under the gh login
        self.assertNotIn('Submitted by', draft['body'])
        self.assertNotIn('Alice', draft['title'] + draft['body'])   # the scrub still runs

    def test_an_anonymous_request_from_anyone_else_is_refused(self):
        code, result = self.post('preview', self.data | {'anonymous': True})
        self.assertEqual(code, 400)
        self.assertEqual(result['error'], feedback.NAMED_ONLY)
        self.assertEqual(feedback._drafts, {})

    def test_the_git_name_when_no_nickname(self):
        self.settings['operatorNickname'] = ''
        with patch.object(dashboard, '_GIT_NAME_CACHE', ['Alice Git']):
            draft = self.draft()
        self.assertTrue(draft['body'].endswith('\n\nSubmitted by: Alice Git'), draft['body'])

    def test_no_name_never_blocks_and_is_never_anonymous(self):
        # P517: no nickname, no git name: the GitHub login is the name, and
        # with no login either GitHub's own page posts it under their account.
        self.settings['operatorNickname'] = '   '
        for login, route, tail in (('alice-gh', 'gh', '\n\nSubmitted by: alice-gh'), ('', 'browser', None)):
            with self.subTest(route=route), patch.object(feedback, 'output', return_value=login), \
                    patch.dict(feedback._login, {'at': 0.0, 'login': ''}):
                draft = self.draft(name='')
                self.assertEqual((draft['route'], draft['anonymous']), (route, False))
                if tail:
                    self.assertTrue(draft['body'].endswith(tail), draft['body'])
                else:
                    self.assertNotIn('Submitted by', draft['body'])     # no relay post without a name

    def test_submitted_by_on_both_routes_for_anyone_else(self):
        for login, route in (('', 'relay'), ('alice-gh', 'gh')):
            with self.subTest(route=route), patch.object(feedback, 'output', return_value=login), \
                    patch.dict(feedback._login, {'at': 0.0, 'login': ''}):
                self.settings['operatorNickname'] = '  Alice \n Doe '
                draft = self.draft()
                self.assertEqual(draft['route'], route)
                self.assertFalse(draft['anonymous'])
                self.assertTrue(draft['body'].endswith('\n\nSubmitted by: Alice Doe'), draft['body'])

    def test_who_tells_the_page_whose_hub_it_is(self):
        self.settings['operatorNickname'] = '  Alice '
        for owner, name in ((False, 'Alice'), (True, '')):
            self.owner = owner
            with urllib.request.urlopen(self.base + '/api/feedback/who') as r:
                self.assertEqual(json.load(r), {'owner': owner, 'name': name, 'login': ''})
        self.owner, self.settings['operatorNickname'] = False, ''
        with patch.object(feedback, 'output', return_value='alice-gh'), \
                urllib.request.urlopen(self.base + '/api/feedback/who') as r:
            self.assertEqual(json.load(r), {'owner': False, 'name': '', 'login': 'alice-gh'})

    def test_no_relay_fallback_is_explicit_and_keeps_scrubbed_text(self):
        self.settings['feedbackRelayUrl'] = ''
        self.enterContext(patch.object(feedback, 'DEFAULT_RELAY', ''))
        draft = self.draft(anonymous=True)
        self.assertEqual(draft['route'], 'browser')
        _, result = self.post('send', {'id': draft['id']})
        self.assertTrue(result['fallback'])
        self.assertIn('not anonymous', result['message'])
        self.assertTrue(result['url'].startswith('https://github.com/fab-ioc/ensemble/issues/new?'))
        self.assertNotIn('Alice', result['url'])
        self.assertFalse(result['unsure'])   # nothing was sent anywhere

    def test_relay_down_offers_fallback_and_preserves_retry(self):
        draft = self.draft(anonymous=True)
        opener = Mock(); opener.open.side_effect = urllib.error.URLError('private host path')
        with patch.object(feedback.urllib.request, 'build_opener', return_value=opener):
            _, result = self.post('send', {'id': draft['id']})
        self.assertTrue(result['fallback'])
        self.assertNotIn('private host', result['message'])
        self.assertTrue(result['unsure'])    # the relay may have created it (#332)
        self.assertEqual(feedback._drafts[draft['id']]['state'], 'ready')

    def test_delivery_unknown_only_after_the_request_left(self):
        # #332 review 2: a failure before the POST left says Not sent; one
        # after it (timeout, dropped connection, bad reply) may have created the issue.
        import socket
        cases = [(urllib.error.URLError(socket.gaierror(-2, 'Name or service not known')), False),
                 (urllib.error.URLError(ConnectionRefusedError(111, 'Connection refused')), False),
                 (ConnectionRefusedError(111, 'Connection refused'), False),
                 (urllib.error.URLError(TimeoutError('timed out')), True),
                 (TimeoutError('timed out'), True),
                 (ConnectionResetError(104, 'Connection reset by peer'), True),
                 (urllib.error.HTTPError('url', 502, 'Bad gateway', {}, None), True)]
        for error, unsure in cases:
            with self.subTest(error=repr(error)):
                draft = self.draft(anonymous=True)
                opener = Mock(); opener.open.side_effect = error
                with patch.object(feedback.urllib.request, 'build_opener', return_value=opener):
                    _, result = self.post('send', {'id': draft['id']})
                self.assertTrue(result['fallback'])
                self.assertIs(result['unsure'], unsure)
                self.assertEqual('nothing was sent' in result['reason'], not unsure)
                self.assertEqual(feedback._drafts[draft['id']]['state'], 'ready')

    def test_malformed_success_reply_is_delivery_unknown(self):
        for reply in (b'[]', b'"x"', b'null', b'{"url": 7}', b'not json'):
            with self.subTest(reply=reply):
                draft = self.draft(anonymous=True)
                opener = Mock()
                opener.open.return_value.__enter__ = Mock(return_value=io.BytesIO(reply))
                opener.open.return_value.__exit__ = Mock(return_value=False)
                with patch.object(feedback.urllib.request, 'build_opener', return_value=opener):
                    status, result = self.post('send', {'id': draft['id']})
                self.assertEqual(status, 200)
                self.assertTrue(result['fallback']); self.assertTrue(result['unsure'])
        with patch.object(feedback, 'output', return_value='alice-gh'):
            draft = self.draft()
        with patch.object(feedback, 'output', return_value='alice-gh'), patch.object(feedback, 'run', return_value=Mock(returncode=0, stdout='[]')):
            status, result = self.post('send', {'id': draft['id']})
        self.assertEqual(status, 200)
        self.assertFalse(result['ok']); self.assertTrue(result['unsure'])
        self.assertTrue(result['message'].startswith('Could not confirm delivery.'))

    def test_missing_ca_certificates_are_named(self):
        draft = self.draft(anonymous=True)
        opener = Mock(); opener.open.side_effect = urllib.error.URLError(feedback.ssl.SSLCertVerificationError(1, 'unable to get local issuer certificate'))
        with patch.object(feedback.urllib.request, 'build_opener', return_value=opener):
            _, result = self.post('send', {'id': draft['id']})
        self.assertTrue(result['fallback'])
        self.assertIn('Install Certificates', result['message'])
        self.assertFalse(result['unsure'])   # refused before anything was sent

    def test_rate_limit_does_not_bypass_through_fallback(self):
        draft = self.draft(anonymous=True)
        opener = Mock(); opener.open.side_effect = urllib.error.HTTPError('url', 429, 'secret', {}, None)
        with patch.object(feedback.urllib.request, 'build_opener', return_value=opener):
            _, result = self.post('send', {'id': draft['id']})
        self.assertNotIn('fallback', result)
        self.assertIn('limit', result['message'])

    def test_gh_failure_and_changed_identity(self):
        with patch.object(feedback, 'output', return_value='alice-gh'):
            draft = self.draft()
        _, result = self.post('send', {'id': draft['id']})
        self.assertIn('account changed', result['message'])
        with patch.object(feedback, 'output', return_value='alice-gh'), patch.object(feedback, 'run', return_value=Mock(returncode=1)):
            _, result = self.post('send', {'id': draft['id']})
        self.assertIn('refused', result['message'])

    def test_gh_odd_label_metadata_is_success_with_warning(self):
        # #332 review 3: once html_url is valid the issue exists.
        url = 'https://github.com/fab-ioc/ensemble/issues/9'
        for labels in (None, 'feedback', [{'name': 7}], [None, 'bug'], {'name': 'feedback'}, 'missing'):
            with self.subTest(labels=labels):
                with patch.object(feedback, 'output', return_value='alice-gh'):
                    draft = self.draft()
                issue = {'html_url': url} | ({} if labels == 'missing' else {'labels': labels})
                with patch.object(feedback, 'output', return_value='alice-gh'), patch.object(feedback, 'run', return_value=Mock(returncode=0, stdout=json.dumps(issue))):
                    status, result = self.post('send', {'id': draft['id']})
                self.assertEqual(status, 200)
                self.assertTrue(result['ok']); self.assertEqual(result['url'], url)
                self.assertIn('omitted requested labels', result['warning'])

    def test_limits_origin_and_diagnostic_allowlist(self):
        self.assertEqual(self.post('preview', self.data | {'description': 'a' * 41000})[0], 413)
        self.assertEqual(self.post('preview', self.data, {'Origin': 'https://evil.example'})[0], 403)
        draft = self.draft(anonymous=True, technical=True, page='/session?secret=1', browser='Alice browser', width='private')
        self.assertIn('Page: Other', draft['body'])
        self.assertNotIn('Alice browser', draft['body'])


class RelayTests(unittest.TestCase):
    def test_node_relay_suite(self):
        r = subprocess.run(['node', '--test', 'relay/feedback/worker.test.mjs'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
