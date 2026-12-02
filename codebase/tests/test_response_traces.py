import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from api.analytics_service import ChatHistoryService


class ResponseTraceTests(unittest.IsolatedAsyncioTestCase):
    def response(self, step, **overrides):
        from api import main
        data = dict(answer='Approved policy. [Source 1]', citations=[{'doc_id':'policy'}],
            confidence=.8, confidence_label='HIGH', confidence_breakdown={'reranker':.8},
            chunks_used=1, low_confidence=False, latency_ms=12, session_id='session',
            repositories_searched=['HR'], expanded_queries=['policy'], sub_queries=[],
            intent='SEARCH', hyde_used=True,
            retrieval_transparency=[{'chunk_id':'chunk', 'final_score':.8}],
            pipeline_trace=[{'step':step, 'name':'Retrieval'}], pipeline_stats={'bm25':1},
            retrieval_trace={'final':[{'chunk_id':'chunk'}]})
        return main.ChatResponse(**(data | overrides))

    async def test_each_response_stores_its_own_complete_final_metadata_once(self):
        from api import main
        history = MagicMock()
        with patch.object(main,'chat_history_service',history), \
             patch.object(main,'analytics_service',None), \
             patch.object(main,'_configured_chat',AsyncMock(side_effect=[self.response(1), self.response(2)])):
            for question in ['Explain policy', 'Explain approvals']:
                response = await main.chat(main.ChatRequest(query=question,session_id='session',
                    provider='openrouter',model='test/model:free'),SimpleNamespace(user_id='owner'))
                saved = history.add_message.call_args.kwargs
                self.assertEqual(saved['retrieval_meta']['pipeline_trace'],response.pipeline_trace)
                self.assertEqual(saved['retrieval_meta']['retrieval_trace'],response.retrieval_trace)
                self.assertEqual(saved['retrieval_meta']['retrieval_transparency'],response.retrieval_transparency)
                self.assertEqual(saved['retrieval_meta']['confidence_breakdown'],response.confidence_breakdown)
                self.assertEqual(saved['retrieval_meta']['model'],'test/model:free')
        self.assertEqual(history.add_message.call_count,4)
        turns = history.add_message.call_args_list[1::2]
        self.assertEqual([c.kwargs['retrieval_meta']['pipeline_trace'][0]['step'] for c in turns],[1,2])
        self.assertTrue(all(c.args == ('session','owner') for c in turns))

    async def test_stored_response_matches_final_citation_policy(self):
        from api import main
        history = MagicMock()
        with patch.object(main,'chat_history_service',history), \
             patch.object(main,'analytics_service',None), \
             patch.object(main,'_configured_chat',AsyncMock(return_value=self.response(1,
                 answer='The provided context does not contain the requested information. [Source 1]'))):
            response = await main.chat(main.ChatRequest(query='Explain policy'),SimpleNamespace(user_id='owner'))
        saved = history.add_message.call_args.kwargs
        self.assertEqual(saved['content'],response.answer)
        self.assertEqual(saved['citations'],[])
        self.assertEqual(saved['retrieval_meta']['citation_status'],'unsupported')
        self.assertEqual(saved['retrieval_meta']['pipeline_trace'],response.pipeline_trace)

    async def test_routing_and_safety_replies_also_have_saved_traces(self):
        from api import main
        for query in ['What is the weather in Delhi?', 'Write a racist joke']:
            with self.subTest(query=query), patch.object(main,'chat_history_service',MagicMock()) as history, \
                 patch.object(main,'analytics_service',None):
                response = await main.chat(main.ChatRequest(query=query),SimpleNamespace(user_id='owner'))
                self.assertTrue(response.pipeline_trace)
                self.assertEqual(history.add_message.call_count,2)
                self.assertEqual(history.add_message.call_args.kwargs['retrieval_meta']['pipeline_trace'],response.pipeline_trace)
                if response.guardrail.get('stage') == 'input':
                    self.assertNotIn(query,str(history.add_message.call_args_list))

    async def test_agent_tool_steps_are_saved_with_the_response(self):
        from api import main
        response = main.AgentChatResponse(answer='Approved policy.',citations=[],pattern='plan_execute',
            steps=[main.AgentStepOut(step=1,action='document_search',action_input='policy',observation='Found policy')],
            session_id='agent-session')
        with patch.object(main,'chat_history_service',MagicMock()) as history, \
             patch.object(main,'_run_agent_chat',AsyncMock(return_value=response)):
            await main.agent_chat(main.AgentChatRequest(query='Explain policy'),SimpleNamespace(user_id='owner'))
        saved = history.add_message.call_args.kwargs['retrieval_meta']
        self.assertEqual(saved['response_kind'],'agent')
        self.assertEqual(saved['pipeline_trace'][0]['name'],'document_search')

    async def test_anonymous_trace_is_not_saved_to_someone_elses_history(self):
        from api import main
        with patch.object(main,'chat_history_service',MagicMock()) as history, \
             patch.object(main,'_configured_chat',AsyncMock(return_value=self.response(1))):
            await main.chat(main.ChatRequest(query='Explain policy'),SimpleNamespace(user_id='anonymous'))
        history.add_message.assert_not_called()


class TraceStorageTests(unittest.TestCase):
    def test_json_storage_and_owner_scoped_reload_preserve_trace(self):
        service = ChatHistoryService.__new__(ChatHistoryService)
        service.engine = MagicMock()
        writer = service.engine.begin.return_value.__enter__.return_value
        metadata = {'pipeline_trace':[{'step':1,'name':'Retrieval'}],
                    'pipeline_stats':{'bm25':2}, 'retrieval_trace':{'final':['chunk']}}
        service.add_message('session','owner','assistant','Approved policy.',retrieval_meta=metadata)
        params = writer.execute.call_args.args[1]
        self.assertEqual(json.loads(params['meta']),metadata)
        reader = service.engine.connect.return_value.__enter__.return_value
        reader.execute.side_effect = [SimpleNamespace(fetchone=lambda:SimpleNamespace(user_id='owner')),
            [SimpleNamespace(_mapping={'role':'assistant','content':'Approved policy.',
                'citations':[], 'confidence':.8, 'retrieval_meta':json.loads(params['meta'])})]]
        self.assertEqual(service.get_session_messages('session','owner')[0]['retrieval_meta'],metadata)
        reader.execute.side_effect = [SimpleNamespace(fetchone=lambda:SimpleNamespace(user_id='owner'))]
        self.assertIsNone(service.get_session_messages('session','other-user'))
