"""Synthetic, offline article conversation persistence and ownership regressions."""
import sys,time,unittest,threading
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT/'tests'),str(ROOT/'web'),str(ROOT/'pipeline')]
import check_server
from test_conversations import Env, SENTENCE
from test_articles import _extract, OTHER
from test_security import Server as AuthServer

class ArticleConversationTests(unittest.TestCase):
    def test_cancelled_article_remains_cancelled_in_history_after_restart(self):
        gate=threading.Event(); e=Env(search_gate=gate);e.app.articles.extract_complete=_extract
        try:
            _,conv=e.req('POST','/api/conversations',{'title':'synthetic'});path='/api/conversations/'+conv['id']+'/messages'
            _,posted=e.req('POST',path,{'text':'article','article':{'text':'The museum opened in 1998.'}});aid=posted['article']['id']
            for _ in range(300):
                _,article=e.req('GET','/api/articles/'+aid)
                if article['status']!='running':break
                time.sleep(.02)
            self.assertEqual(e.req('POST','/api/articles/'+aid+'/check',{'ids':[article['candidates'][0]['id']]})[0],202)
            for _ in range(300):
                if e.calls.search:break
                time.sleep(.02)
            self.assertTrue(e.calls.search)
            self.assertEqual(e.req('POST','/api/articles/'+aid+'/cancel',{})[0],202);gate.set()
            for _ in range(300):
                _,article=e.req('GET','/api/articles/'+aid)
                if article['status']!='running':break
                time.sleep(.02)
            self.assertTrue(article['cancelled'])
            fresh=check_server.App(jobs_dir=e.root/'jobs',cache_dir=e.root/'pages');self.assertTrue(fresh.conversation(conv['id'])['articles'][aid]['cancelled']);fresh.store.close()
        finally:gate.set();e.close()

    def test_failed_fetch_message_is_recorded_once(self):
        e=Env()
        try:
            _,conv=e.req('POST','/api/conversations',{'title':'synthetic'});path='/api/conversations/'+conv['id']+'/messages'
            body={'text':'https://example.test/article','article_error':'Could not fetch the article.','idempotency_key':'failure-1'}
            self.assertEqual(e.req('POST',path,body)[0],202);self.assertTrue(e.req('POST',path,body)[1]['idempotent_replay'])
            _,history=e.req('GET','/api/conversations/'+conv['id']);self.assertEqual(len(history['messages']),2);self.assertEqual(history['messages'][1]['text'],'Could not fetch the article.')
        finally:e.close()

    def test_article_messages_reuse_and_restart_with_selected_claims(self):
        e=Env();e.app.articles.extract_complete=_extract
        try:
            _,conv=e.req('POST','/api/conversations',{'title':'synthetic'}); path='/api/conversations/'+conv['id']+'/messages'
            body={'text':'Synthetic article','idempotency_key':'same-request','article':{'text':'The museum opened in 1998. The museum closed in 2003.'}}
            status,first=e.req('POST',path,body);self.assertEqual(status,202);aid=first['article']['id']
            status,again=e.req('POST',path,body);self.assertEqual(again['article']['id'],aid)
            for _ in range(300):
                _,article=e.req('GET','/api/articles/'+aid)
                if article['status']!='running':break
                time.sleep(.02)
            self.assertEqual(len(article['candidates']),2)
            status,checked=e.req('POST','/api/articles/'+aid+'/check',{'ids':[c['id'] for c in article['candidates']]});self.assertEqual(status,202)
            for _ in range(300):
                _,article=e.req('GET','/api/articles/'+aid)
                if article['status']!='running':break
                time.sleep(.02)
            self.assertEqual(len(article['selected']),2)
            _,history=e.req('GET','/api/conversations/'+conv['id']);self.assertEqual(len(history['messages']),2);self.assertEqual(len(history['articles'][aid]['claims']),2)
            fresh=check_server.App(jobs_dir=e.root/'jobs',cache_dir=e.root/'pages');reopened=fresh.conversation(conv['id']);self.assertEqual(len(reopened['articles'][aid]['claims']),2)
            self.assertEqual(reopened['articles'][aid]['source_text'],body['article']['text']);fresh.store.close()
        finally:e.close()

    def test_other_user_cannot_view_article_in_conversation(self):
        s=AuthServer({'FACTTHREAD_AUTH':'token'});s.app.articles.extract_complete=_extract
        try:
            _,conv,_=s.req('POST','/api/conversations',{'title':'private'},user='alice')
            status,out,_=s.req('POST','/api/conversations/'+conv['id']+'/messages',{'text':'article','article':{'text':SENTENCE}},user='alice');self.assertEqual(status,202)
            aid=out['article']['id'];self.assertEqual(out['article']['source_text'],SENTENCE);self.assertEqual(s.req('GET','/api/conversations/'+conv['id'],user='bob')[0],404);self.assertEqual(s.req('GET','/api/articles/'+aid,user='bob')[0],404)
            for _ in range(300):
                _,v,_=s.req('GET','/api/articles/'+aid,user='alice')
                if v['status']!='running':break
                time.sleep(.02)
        finally:s.close()

    def test_other_users_upload_cannot_be_attached_to_article(self):
        s=AuthServer({'FACTTHREAD_AUTH':'token'})
        try:
            _,conv,_=s.req('POST','/api/conversations',{'title':'private'},user='alice')
            s.app.store.set_owner('upload','0123456789abcdef','bob')
            status,_,_=s.req('POST','/api/conversations/'+conv['id']+'/messages',
                {'text':'article','article':{'text':SENTENCE,'upload_id':'0123456789abcdef'}},user='alice')
            self.assertEqual(status,404)
        finally:s.close()

if __name__=='__main__':unittest.main()
