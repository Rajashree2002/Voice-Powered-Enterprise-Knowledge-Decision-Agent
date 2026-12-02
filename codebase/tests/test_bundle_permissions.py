import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from api.bundles_help_admin import BundleService


class BundlePermissionTests(unittest.TestCase):
    def connection(self, allowed, roles=None):
        conn = MagicMock()
        account = {'role':'employee','access_roles':roles or ['ENGINEERING','PROJECTS'],'is_active':True}
        conn.execute.return_value.mappings.return_value.one_or_none.return_value = account
        conn.execute.return_value.scalars.return_value.all.return_value = allowed
        return conn

    def test_developer_validation_uses_current_repository_permissions(self):
        conn = self.connection(['engineering','project'])
        BundleService._validate_documents(conn,'developer',['engineering','project'])
        params = conn.execute.call_args.args[1]
        self.assertEqual(params['repositories'],['Engineering','Projects'])
        self.assertFalse(params['is_admin'])
        self.assertIn('repo_acl',str(conn.execute.call_args.args[0]))

    def test_cross_department_and_unknown_documents_are_rejected(self):
        for forbidden in ('hr','finance','it','unknown'):
            with self.subTest(forbidden=forbidden):
                conn = self.connection(['engineering'])
                with self.assertRaises(HTTPException) as caught:
                    BundleService._validate_documents(conn,'developer',['engineering',forbidden])
                self.assertEqual(caught.exception.status_code,403)

    def test_single_file_grants_do_not_grant_a_whole_repository(self):
        doc_id = '12345678-1234-4234-8234-123456789abc'
        conn = self.connection([doc_id],['ENGINEERING','PROJECTS','FILE:'+doc_id])
        BundleService._validate_documents(conn,'developer',[doc_id])
        params = conn.execute.call_args.args[1]
        self.assertEqual(params['granted_ids'],[doc_id])
        self.assertNotIn('Finance',params['repositories'])

    def test_inactive_or_missing_account_is_rejected(self):
        for account in (None,{'is_active':False}):
            conn = self.connection([])
            conn.execute.return_value.mappings.return_value.one_or_none.return_value = account
            with self.assertRaises(HTTPException):
                BundleService._validate_documents(conn,'developer',['hr'])

    def service(self):
        service = BundleService.__new__(BundleService)
        service.engine = MagicMock()
        return service,service.engine.begin.return_value.__enter__.return_value

    def test_create_rejects_forbidden_documents_before_insert(self):
        service,conn = self.service()
        with patch.object(service,'_validate_documents',side_effect=HTTPException(403,'Forbidden')):
            with self.assertRaises(HTTPException):
                service.create_bundle('developer','Forbidden',['hr'])
        self.assertFalse(any('INSERT' in str(c.args[0]) for c in conn.execute.call_args_list))

    def test_update_revalidates_existing_documents_when_renaming(self):
        service,conn = self.service()
        conn.execute.return_value.fetchone.return_value = SimpleNamespace(_mapping={'name':'Old','document_ids':['hr']})
        with patch.object(service,'_validate_documents',side_effect=HTTPException(403,'Forbidden')) as validate:
            with self.assertRaises(HTTPException):
                service.update_bundle('developer','bundle',name='Renamed')
        validate.assert_called_once_with(conn,'developer',['hr'])
        self.assertFalse(any('UPDATE bundles' in str(c.args[0]) for c in conn.execute.call_args_list))

    def test_apply_rejects_legacy_bundle_with_now_forbidden_documents(self):
        service,conn = self.service()
        with patch.object(service,'get_bundle',return_value={'document_ids':['hr']}), \
             patch.object(service,'_validate_documents',side_effect=HTTPException(403,'Forbidden')):
            with self.assertRaises(HTTPException):
                service.apply_bundle('developer','bundle','chat')
        self.assertFalse(any('INSERT' in str(c.args[0]) for c in conn.execute.call_args_list))

    def test_apply_cannot_modify_another_users_chat(self):
        service,conn = self.service()
        conn.execute.return_value.rowcount = 0
        with patch.object(service,'get_bundle',return_value={'document_ids':['engineering']}), \
             patch.object(service,'_validate_documents'):
            with self.assertRaises(HTTPException) as caught:
                service.apply_bundle('developer','bundle','someone-elses-chat')
        self.assertEqual(caught.exception.status_code,404)
        self.assertIn('WHERE chat_sessions.user_id = EXCLUDED.user_id',str(conn.execute.call_args.args[0]))
