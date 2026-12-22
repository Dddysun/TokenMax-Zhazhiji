"""Synthetic records only. No prompts or writes to any installed client."""
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from account_display import display_snapshot
from catalog import refresh_catalog
import claude_usage
from desktop import DesktopAdapter, DesktopError, DesktopOwnerUnavailable
from guardian import Store
from paginated import project
from shared_server import SharedServer
from ui import transport_ready


class CurrentHistory(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = sqlite3.connect(self.root / 'thread_history_1.sqlite')
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE thread_turns(thread_id,turn_id,status,started_at,rollout_ordinal);
            CREATE TABLE thread_items(thread_id,turn_id,item_type,item_json,created_at_ms,rollout_ordinal);
            INSERT INTO thread_turns VALUES ('a','old','completed',1000,1),('a','new','inProgress',1450,2);
            INSERT INTO thread_items VALUES ('a','old','agentMessage','{"type":"agentMessage","phase":"final_answer","text":"old"}',1234000,1);
            INSERT INTO thread_items VALUES ('a','new','userMessage','{"text":"private"}',1455000,2);
        """)

    def test_recent_history_expires_without_inheriting_other_turn_content(self):
        row = project(self.root, ['a'], 1500, 90)['a']
        self.assertEqual(row['runtime'], {'type':'active','source':'history'})
        self.assertIsNone(row['execution_stage']['text'])
        self.assertEqual(project(self.root, ['a'], 1600, 90)['a']['status'], 'unknown')
        self.assertEqual(project(self.root, ['a'], 1400, 90)['a']['status'], 'unknown')
        self.assertNotIn('private', json.dumps(row))

    async def test_account_scoped_progress_and_read_only(self):
        with self.db:
            self.db.execute('INSERT INTO thread_items VALUES(?,?,?,?,?,?)',
                ('a','new','agentMessage',json.dumps(dict(type='agentMessage', phase='commentary', text='Next step')),1485000,3))
        catalog = sqlite3.connect(self.root / 'state_5.sqlite')
        self.addCleanup(catalog.close)
        catalog.executescript("""
            CREATE TABLE threads(id,name,title,updated_at,creator_account_id,rollout_path,archived,source,history_mode);
            INSERT INTO threads VALUES ('a','Task','',1485,'me',null,0,'vscode','paginated'),
                                       ('b','Other','',1487,'another',null,0,'vscode','paginated'),
                                       ('c','Unknown','',1488,null,null,0,'vscode','paginated');
        """)
        store = Store(self.root / 'state')
        self.addCleanup(store.close)
        store.put('account_display',{'account':{'id':'me'}})
        result = await refresh_catalog(object(), store, dict(desktop_database=str(self.root/'state_5.sqlite'),
                                       control_available=False), 'scope')
        self.assertEqual([row['id'] for row in result['items']], ['a'])
        self.assertEqual(result['items'][0]['execution_stage']['text'], 'Next step')
        self.assertFalse(result['items'][0]['can_control'])

    def test_history_bad_schema(self):
        self.db.execute("DROP TABLE thread_items")
        self.assertEqual(project(self.root, ['a'], 1560, 90), {})

    def test_no_mixing_profiles(self):
        with patch('account_display.local_profile', return_value={'id':'old', 'name':'Other'}):
            profile = display_snapshot({'account': {'type':'chatgpt'}}, {'accountId':'new'}, 'codex', 10)['account']
        self.assertEqual(profile['id'],'new')
        self.assertIsNone(profile['name'])


class ClaudeSignals(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.line = self.root / 'claude-windows.json'
        self.history = self.root / 'history.json'

    def test_latest_desktop_snapshot_no_account_or_inferred_reset(self):
        self.history.write_text(json.dumps({'version':2,'samples':[
            {'org':'other','t':250000,'u':{'fh':98}},
            {'org':'private','t':300000,'u':{'sd':14.5}}]}))
        output = claude_usage.snapshot(self.history,self.line,1000)
        self.assertTrue(output['stale'])
        self.assertFalse(output['can_control'])
        self.assertNotIn('private',json.dumps(output))
        self.assertEqual([x['remaining'] for x in output['quota_windows']],[85.5])
        self.assertIsNone(output['quota_windows'][0]['reset'])
        self.assertIsNone(claude_usage.snapshot(self.history,self.line,230))

    def test_statusline_allowlist_and_expiry(self):
        raw = {'cwd':'secret','model':'secret','rate_limits':{
            'five_hour':{'used_percentage':4.2,'resets_at':999,'secret':'value'},
            'seven_day':{'used_percentage':False,'resets_at':2000}}}
        with patch('claude_usage.time.time', return_value=950):
            claude_usage.capture(io.BytesIO(json.dumps(raw).encode()), self.root)
        self.assertNotIn('secret',self.line.read_text())
        current = claude_usage.snapshot(self.history,self.line,960)
        self.assertFalse(current['stale'])
        self.assertEqual([x['remaining'] for x in current['quota_windows']], [95.8])
        self.assertIsNone(claude_usage.snapshot(self.history,self.line,1000))

    def test_unknown_data_is_not_quota(self):
        for bad in ('junk','null','{"samples": []}','{"version": 2,"samples":[{"t":5000,"u":{"fh":101}}]}'):
            self.history.write_text(bad)
            self.assertIsNone(claude_usage.snapshot(self.history, self.line, 50))


class Transport(unittest.IsolatedAsyncioTestCase):
    async def test_unrecognized_mac_client_does_not_block_quota(self):
        with patch('desktop.IS_WINDOWS',False), patch.dict('os.environ',{'TOKENMAX_SHARED_CODEX':'0'}), \
             patch('compatibility.desktop_compatibility',return_value={'supported':False}):
            q = AsyncMock()
            q.call.return_value = {'accountId':'a'}
            adapter = DesktopAdapter(q, {'desktop_control_enabled':True})
            await adapter.start()
            q.start.assert_awaited_once()
            self.assertFalse(adapter.control_available)
            self.assertEqual((await adapter.call("account/rateLimits/read"))['accountId'],'a')
            with self.assertRaises(DesktopError):
                await adapter.call('turn/start',{'threadId':'chat'})
            with self.assertRaises(DesktopError):
                await adapter.ensure_loaded("chat")
            await adapter.close()

    def test_no_implicit_permission(self):
        cfg = {'desktop_control_enabled':True}
        self.assertFalse(transport_ready({},cfg,{'supported':True}))
        with patch.dict('os.environ',{'TOKENMAX_SHARED_CODEX':'0'}):
            self.assertFalse(transport_ready({'control_available':True,'control_transport':'shared'},cfg,{'supported':True}))

    async def asyncSetUp(self):
        self.a = SharedServer()
        self.a.disconnected = False
        self.owned = patch('shared_server.owned_threads',return_value={'chat'})
        self.owned.start()
        self.addCleanup(self.owned.stop)
        self.response = {
            'account/read':{'account':{'type':'chatgpt','email':'fixture@example.invalid'}},
            'account/rateLimits/read':{'accountId':'fixture','ordinaryUsageAllowed':True,
                'rateLimits':{'limitId':'codex','primary':{'usedPercent':15,'windowDurationMins':10080,
                               'resetsAt':int(time.time())+300},'secondary':None}},
            'thread/loaded/list':{'data':['other','chat']},
            'thread/read':{'thread':{'id':'chat','canAcceptDirectInput':True,'status':{'type':'idle'}}},
            'thread/turns/list':{'data':[{'id':'first','status':'completed','startedAt':500}]},
            'thread/queue/list':{'data':[]},'thread/goal/get':{'goal':None},
            'turn/start':{'turn':{'id':'next','status':'inProgress'}}, 'turn/interrupt':{}}
        self.calls = []
        async def call(method, params):
            self.calls.append(method)
            return self.response[method]
        self.a.call = call
        self.req = {'threadId':'chat','clientUserMessageId':'item','input':[]}
        ids = await self.a.discover('fixture','fixture@example.invalid')
        self.assertEqual(ids,['chat'])

    async def test_opt_in_adapter_end_to_end_with_fixture_server(self):
        q = AsyncMock()
        with patch.dict('os.environ', {'TOKENMAX_SHARED_CODEX':'1'}), patch('desktop.IS_WINDOWS',False):
            adapter = DesktopAdapter(q, {"desktop_control_enabled": True})
            await adapter.start()
            adapter.ipc = self.a
            adapter.workspace, adapter.login = adapter.identity_fields = ('fixture','fixture@example.invalid')
            self.assertTrue(await adapter.refresh_control())
            self.assertEqual(await adapter.discover(), ['chat'])
            await adapter.ensure_loaded('chat')
            self.assertTrue(await adapter.verify_latest('chat','first'))
            with self.assertRaises(DesktopError):
                await adapter.call('turn/start', dict(self.req, _guardian_expected_turn_id='other'))
            reply = await adapter.call('turn/start', dict(self.req, _guardian_expected_turn_id='first'))
            self.assertEqual(reply['turn']['id'],'next')
            self.assertEqual(self.calls.count('turn/start'),1)
            await adapter.close()

    async def test_shared_no_alias_or_cross_account_write(self):
        with self.assertRaises(DesktopOwnerUnavailable):
            await self.a.snapshot('other')
        self.response['account/rateLimits/read']['accountId']='other'
        with self.assertRaises(DesktopError):
            await self.a.dispatch('chat',self.req,'first')
        self.assertNotIn('turn/start',self.calls)
        self.assertTrue(self.a.disconnected)

    async def test_shared_queue_goal_approval_or_new_turn_blocks_writes(self):
        for field,key,value in [('thread/queue/list','data',[{}]), ('thread/goal/get','goal',{'status':'active'}),
            ('thread/read','thread',{'id':'chat','status':{'type':'idle','activeFlags':['approval']},'canAcceptDirectInput':True}),
            ('thread/read','thread',{'id':'chat','status':{'type':'idle'},'canAcceptDirectInput':False})]:
            with patch.dict(self.response[field],{key:value}), self.assertRaises(DesktopError):
                await self.a.dispatch('chat',self.req,'first')
        with self.assertRaises(DesktopError):
            await self.a.dispatch('chat',self.req,'replaced')
        self.assertNotIn('turn/start',self.calls)

    async def test_shared_acknowledgement_and_expected_interrupt(self):
        result = await self.a.dispatch('chat',self.req,'first')
        self.assertEqual(result['turn']['id'],'next')
        self.assertEqual(self.calls.count('turn/start'),1)
        self.response['thread/turns/list']['data'][0].update(id='next',status='inProgress')
        self.response['thread/read']['thread']['status']={'type':'active','activeFlags':[]}
        with self.assertRaises(DesktopError):
            await self.a.interrupt('chat','first')
        self.assertEqual((await self.a.interrupt('chat','next'))['interruptedTurnId'],'next')
        self.assertEqual(self.calls.count('turn/interrupt'),1)
        self.assertNotIn('thread/resume',self.calls)

    async def test_last_second_limit_change_blocks_shared_dispatch(self):
        self.response["account/rateLimits/read"]["rateLimits"]["primary"]["usedPercent"] = 95
        with self.assertRaises(DesktopError):
            await self.a.dispatch("chat", self.req, "first")
        self.assertNotIn("turn/start", self.calls)

    async def test_ambiguous_send_is_never_retried(self):
        self.response['turn/start']={}
        with self.assertRaises(DesktopError):
            await self.a.dispatch('chat',self.req,'first')
        self.assertEqual(self.calls.count('turn/start'),1)
