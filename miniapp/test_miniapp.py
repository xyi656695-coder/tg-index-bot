"""Run: python -m unittest discover -s miniapp -p 'test_*.py' -v"""
import hashlib
from contextlib import nullcontext, closing
import resources_workflow as workflow
import operations as ops
import sqlite3
import hmac
import json
import threading
import unittest
import tempfile
import time
from datetime import datetime, timezone, date, timedelta
from decimal import Decimal
from unittest.mock import patch, Mock
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from commerce import (MERCHANT_SQL, ORDERS_SQL, PLANS_SQL, FILTERED_ORDERS_SQL, ORDER_DETAIL_SQL, ADMIN_COUNTS_SQL, ADMIN_ORDERS_SQL, ADMIN_FILTERED_ORDERS_SQL, amount_text, configured_bot_link, read_commerce, read_orders, read_order_detail, read_admin_orders, order_view)
from server import (has_han_text, query_tokens, project_provider_rows, search_score, AppServer, Catalog, HotSearch, MiniClicks, RateLimit, TypeIndex, Unauthorized, configured_admin_only, configured_review_admin, configured_release_access, release_readiness, MAX_CONNECTIONS, catalog_suggestions, one_edit_apart, external_items,
                    hot_term, merge_catalog, rank_resources, recommendations, review_projection, search_catalog, search_scope, telegram_link, telegram_public_chat, send_workflow_notification, verify_init_data)

TOKEN = "12345:test-only-secret"
NOW = 1800000000


def signed(**changes):
    data = {"auth_date": str(NOW), "query_id": "AA", "user": json.dumps({"id": 42, "first_name": "测试"})}
    data.update(changes)
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    sig = hmac.new(secret, "\n".join(f"{k}={data[k]}" for k in sorted(data)).encode(), hashlib.sha256).hexdigest()
    return urlencode({**data, "hash": sig})


class AuthTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(verify_init_data(signed(), TOKEN, NOW)["id"], 42)

    def test_tampered(self):
        with self.assertRaises(Unauthorized):
            verify_init_data(signed().replace("query_id=AA", "query_id=BB"), TOKEN, NOW)

    def test_wrong_token(self):
        with self.assertRaises(Unauthorized):
            verify_init_data(signed(), "wrong", NOW)

    def test_duplicate(self):
        with self.assertRaises(Unauthorized):
            verify_init_data(signed() + "&auth_date=" + str(NOW), TOKEN, NOW)

    def test_expired(self):
        with self.assertRaises(Unauthorized):
            verify_init_data(signed(), TOKEN, NOW + 3601)

    def test_future(self):
        with self.assertRaises(Unauthorized):
            verify_init_data(signed(), TOKEN, NOW - 61)

    def test_user_invalid(self):
        for user in ('[]', '{}', '{"id":true}', '{"id":-1}'):
            with self.subTest(user=user), self.assertRaises(Unauthorized):
                verify_init_data(signed(user=user), TOKEN, NOW)


class AdminPolicyTests(unittest.TestCase):
    def test_disabled(self):
        with patch.dict("os.environ",{"MINIAPP_ADMIN_ONLY":"0"}):
            self.assertIsNone(configured_admin_only())

    def test_enabled(self):
        with patch.dict("os.environ",{"MINIAPP_ADMIN_ONLY":"1","ADMIN_USER_ID":"42"}):
            self.assertEqual(configured_admin_only(),42)
            self.assertIsNone(configured_admin_only(demo=True))

    def test_invalid_fails_closed(self):
        for raw in ("","0","-1","42x","99999999999999999999999"):
            with self.subTest(raw=raw),patch.dict("os.environ",{"MINIAPP_ADMIN_ONLY":"1","ADMIN_USER_ID":raw}):
                with self.assertRaises(ValueError):
                    configured_admin_only()
        with patch.dict("os.environ",{"MINIAPP_ADMIN_ONLY":"oops","ADMIN_USER_ID":"42"}):
            with self.assertRaises(ValueError):
                configured_admin_only()


class ReleasePolicyTests(unittest.TestCase):
    def policy(self, **env):
        with patch.dict("os.environ",{"ADMIN_USER_ID":"42",**env},clear=True):
            return configured_release_access()

    def test_admin_default_even_legacy_zero(self):
        self.assertEqual(self.policy(),("admin",42,None))
        self.assertEqual(self.policy(MINIAPP_ADMIN_ONLY="0"),("admin",42,None))
        self.assertEqual(self.policy(MINIAPP_ADMIN_ONLY="1"),("admin",42,None))

    def test_beta_allowlist(self):
        self.assertEqual(self.policy(MINIAPP_ACCESS_MODE="beta",MINIAPP_BETA_USER_IDS=" 51, 52 "),
                         ("beta",42,frozenset({51,52})))

    def test_beta_invalid_or_oversized(self):
        for raw in ("","0","-12","1.5","42","55,55","55,","9"*20,",".join(map(str,range(100,121)))):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.policy(MINIAPP_ACCESS_MODE="beta",MINIAPP_BETA_USER_IDS=raw)

    def test_public_requires_explicit_confirmation(self):
        for env in ({"MINIAPP_ACCESS_MODE":"public"},
                    {"MINIAPP_PUBLIC_RELEASE":"1"},
                    {"MINIAPP_ACCESS_MODE":"public","MINIAPP_PUBLIC_RELEASE":"1","MINIAPP_ADMIN_ONLY":"1"},
                    {"MINIAPP_ACCESS_MODE":"public","MINIAPP_PUBLIC_RELEASE":"1","MINIAPP_BETA_USER_IDS":"51"}):
            with self.subTest(env=env),self.assertRaises(ValueError):
                self.policy(**env)
        self.assertEqual(self.policy(MINIAPP_ACCESS_MODE="public",MINIAPP_PUBLIC_RELEASE="1"),("public",42,None))

    def test_invalid_admin_and_flags(self):
        for env in ({"ADMIN_USER_ID":""},{"ADMIN_USER_ID":"0"},{"MINIAPP_ACCESS_MODE":"oops"},
                    {"MINIAPP_ADMIN_ONLY":"yes"},{"MINIAPP_PUBLIC_RELEASE":"yes"},
                    {"MINIAPP_ACCESS_MODE":"beta","MINIAPP_ADMIN_ONLY":"1","MINIAPP_BETA_USER_IDS":"51"},
                    {"MINIAPP_ACCESS_MODE":"beta","MINIAPP_PUBLIC_RELEASE":"1","MINIAPP_BETA_USER_IDS":"51"}):
            with self.subTest(env=env),self.assertRaises(ValueError):
                self.policy(**env)

    def test_demo_ignores_production_configuration(self):
        with patch.dict("os.environ",{"MINIAPP_ACCESS_MODE":"invalid"},clear=True):
            self.assertEqual(configured_release_access(True),("demo",None,None))



class CatalogTests(unittest.TestCase):
    def test_url_normalization(self):
        for url in ["https://t.me/Example/12", "https://t.me/s/example/24", "http://telegram.me/EXAMPLE?x=1"]:
            self.assertEqual(telegram_link(url), "https://t.me/example")

    def test_reject_websites_and_private_links(self):
        for url in ["https://evil.com/t.me/example", "https://t.me.evil.com/example",
                    "https://t.me@evil.com/example", "https://user@t.me/example",
                    "https://t.me/+secret", "https://t.me/c/123/22", "https://t.me/share/url",
                    "javascript:alert(1)", "https://t.me/example/foo", "https://t.me/example/1/2"]:
            self.assertEqual(telegram_link(url), "", url)

    def test_disabled_and_pending_never_resurface_from_legacy(self):
        rows = [
            {"name":"下架", "link":"https://t.me/Blocked", "status":"disabled", "directory_id":9},
            {"name":"待审", "link":"https://t.me/pending", "status":"pending"},
            {"name":"可用", "link":"https://t.me/approved", "status":"approved", "category":"工具"},
            {"name":"停用分类", "link":"https://t.me/inactive", "status":"approved", "active":False},
        ]
        legacy = [{"id":9,"link":"https://t.me/other"}, {"link":"https://t.me/s/blocked/42"},
                  {"link":"https://t.me/pending"}, {"link":"https://t.me/approved/1"},
                  {"link":"https://t.me/inactive"}, {"name":"静态","link":"https://t.me/static"}]
        items, blocked = merge_catalog(rows, legacy)
        self.assertEqual({item["id"] for item in items}, {"approved","static"})
        self.assertIn("https://t.me/blocked", blocked)

    def test_external_dedupe_and_block(self):
        raw = [{"url":"https://t.me/s/example/12","title":"甲"},
               {"url":"https://t.me/EXAMPLE/14","title":"乙"},
               {"url":"https://t.me/blocked","title":"下架"},
               {"url":"https://example.com","title":"网页"}]
        result=external_items(raw, {"https://t.me/blocked"})
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["source"], "external")

    def test_rank_and_filter(self):
        items, _ = merge_catalog([
            {"name":"搜搜", "link":"https://t.me/sousou", "status":"approved", "category":"工具"},
            {"name":"中文导航", "description":"搜搜 工具", "link":"https://t.me/nav123", "status":"approved", "category":"学习"}
        ], [])
        self.assertEqual(search_catalog(items, "搜搜")[0]["name"], "搜搜")
        self.assertEqual(len(search_catalog(items,"搜搜","学习")), 1)
        self.assertEqual(search_catalog(items,"不存在"), [])

    def test_rate_limit(self):
        limiter = RateLimit(2,60)
        self.assertTrue(limiter.allow(1))
        self.assertTrue(limiter.allow(1))
        self.assertFalse(limiter.allow(1))
        self.assertTrue(limiter.allow(2))


class SearchV13Tests(unittest.TestCase):
    def setUp(self):
        self.items, self.blocked = merge_catalog([
            {"name":"Python 教程","link":"https://t.me/python_course","category":"学习","status":"approved"},
            {"name":"开发交流","link":"https://t.me/python","category":"工具","status":"approved"},
            {"name":"通用工具","description":"Python 教程及其他","link":"https://t.me/toolbox","category":"工具","status":"approved"},
            {"name":"Python 封禁","link":"https://t.me/blocked","status":"disabled"},
        ], [])
        self.catalog = Mock()
        self.catalog.external.return_value = (external_items([
            {"url":"https://t.me/python","title":"Python"},
            {"url":"https://t.me/blocked","title":"Python"},
            {"url":"https://t.me/new_python","title":"Python 中文群"},
        ],set()),"")

    def test_normalized_exact_username_first(self):
        self.assertEqual(search_catalog(self.items,"ＰＹＴＨＯＮ")[0]["id"],"python")
        self.assertEqual(search_catalog(self.items,"Python教程")[0]["id"],"python_course")
        self.assertEqual(search_catalog(self.items," Python  教程 ")[0]["id"],"python_course")
        self.assertEqual(search_catalog(self.items,"python 不存在"),[])

    def test_direct_handle_and_url(self):
        for q in ("@PYTHON","t.me/python","https://telegram.me/s/Python/12"):
            with self.subTest(q=q):
                self.assertEqual([x["id"] for x in search_catalog(self.items,q)],["python"])

    def test_auto_local_and_catalog_only(self):
        results, _, resolved, n = search_scope(self.catalog,self.items,self.blocked,"python","","auto",42)
        self.assertEqual((resolved,n),("catalog",3))
        self.assertEqual(len(results),3)
        self.assertEqual(search_scope(self.catalog,self.items,self.blocked,"rust","","catalog",42)[0],[])
        self.catalog.external.assert_not_called()

    def test_external_excludes_catalog_and_blocked(self):
        result, _, resolved, n = search_scope(self.catalog,self.items,self.blocked,"python","","external",42)
        self.assertEqual([x["id"] for x in result],["new_python"])
        self.assertEqual((resolved,n),("external",3))
        self.assertEqual(self.catalog.external.call_args.args[2],self.blocked|{x["link"] for x in self.items})

    def test_auto_fallback(self):
        self.catalog.external.return_value = ([], "no match")
        result, note, resolved, n = search_scope(self.catalog,self.items,self.blocked,"rust","","auto",42)
        self.assertEqual((result,note,resolved,n),([],"no match","external",0))
        self.catalog.external.assert_called_once()

    def test_no_external_for_bad_links_or_categories(self):
        for q,category in (("@blocked",""),("https://t.me/+secret",""),("https://example.org/foo",""),("","学习"),("","")):
            with self.subTest(q=q,category=category):
                self.assertEqual(search_scope(self.catalog,self.items,self.blocked,q,category,"external",42)[0],[])
        self.catalog.external.assert_not_called()

    def test_external_rank_and_clean(self):
        raw=[
            {"url":"https://t.me/unrelated","title":"Cooking recipes"},
            {"url":"https://t.me/python_guide/10","title":"教程","content":"Python 介绍"},
            {"url":"https://t.me/s/python_guide/11","title":"Python 指南 – Telegram"},
            {"url":"https://t.me/python","title":"Telegram: View @Python"},
        ]
        result=external_items(raw,set(),"python")
        self.assertEqual([i["id"] for i in result],["python","python_guide"])
        self.assertEqual([i["name"] for i in result],["@python","Python 指南"])
        self.assertEqual([i["id"] for i in external_items(raw,set(),"@python")],["python"])

    def test_provider_cache_and_current_exclusions(self):
        response=Mock()
        response.__enter__=Mock(return_value=response)
        response.__exit__=Mock(return_value=False)
        response.read.return_value=json.dumps({"results":[{"url":"https://t.me/python","title":"Python"}]}).encode()
        with patch.dict("os.environ",{"MINIAPP_EXTERNAL_SEARCH":"1","TAVILY_API_KEY":"tvly-test"}),patch("server.urlopen",return_value=response) as provider:
            c=Catalog(False)
            self.assertEqual(len(c.external("ＰＹＴＨＯＮ",42,set())[0]),1)
            self.assertEqual(c.external(" python ",42,{"https://t.me/python"})[0],[])
            self.assertEqual(len(c.external("Python",43,set())[0]),1)
            provider.assert_called_once()


class SearchV14Tests(unittest.TestCase):
    def setUp(self):
        self.chat = {"id":-100123456,"type":"channel","title":"搜搜官方频道","username":"sou261315",
                     "description":"公开说明","invite_link":"https://t.me/+private","active_usernames":["sou261315","old_alias"]}
        self.response = Mock(status=200)
        self.connection = Mock()
        self.connection.getresponse.return_value = self.response

    def lookup(self, chat):
        self.response.read.return_value=json.dumps({"ok":True,"result":chat}).encode()
        with patch.dict("os.environ",{"BOT_TOKEN":TOKEN}),patch("server.HTTPSConnection",return_value=self.connection) as transport:
            result=telegram_public_chat("sou261315")
            transport.assert_called_once_with("api.telegram.org", timeout=6)
            return result

    def test_getchat_only_public_projection(self):
        rows, kind, aliases=self.lookup(self.chat)
        self.assertEqual(kind,"channel")
        self.assertEqual(rows,[{"url":"https://t.me/sou261315","title":"搜搜官方频道","content":"公开说明"}])
        self.assertIn("https://t.me/old_alias",aliases)
        args, kwargs=self.connection.request.call_args
        self.assertEqual(args,("POST","/bot"+TOKEN+"/getChat"))
        self.assertEqual(json.loads(kwargs["body"]),{"chat_id":"@sou261315"})
        self.connection.close.assert_called()

    def test_getchat_rejects_private_mismatched_direct_messages(self):
        for invalid in ({**self.chat,"type":"private"},{**self.chat,"username":"someone_else"},{**self.chat,"is_direct_messages":True},{**self.chat,"title":""}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.lookup(invalid),([], "", set()))

    def test_getchat_supergroup(self):
        self.assertEqual(self.lookup({**self.chat,"type":"supergroup"})[1],"supergroup")

    def test_getchat_rejects_bad_handle_before_network(self):
        with patch("server.HTTPSConnection") as transport:
            self.assertEqual(telegram_public_chat("https://example.org"),([], "", set()))
            transport.assert_not_called()

    def test_exact_lookup_precedes_provider_and_cache_checks_blocked_alias(self):
        rows=[{"url":"https://t.me/sou261315","title":"官方频道"}]
        with patch.dict("os.environ",{"MINIAPP_EXTERNAL_SEARCH":"1"}),patch("server.telegram_public_chat",return_value=(rows,"channel",{"https://t.me/sou261315","https://t.me/old_alias"})) as lookup,patch("server.urlopen") as provider:
            c=Catalog(False)
            result,note=c.external("https://t.me/sou261315",42,set())
            self.assertEqual((result[0]["lookup"],result[0]["chat_type"],result[0]["source"]),("telegram","channel","external"))
            self.assertEqual(c.external("@sou261315",42,{"https://t.me/old_alias"})[0],[])
            self.assertEqual(c.external("@sou261315",43,set())[0],result)
            lookup.assert_called_once_with("sou261315")
            provider.assert_not_called()

    def test_failed_lookup_tavily_fallback_has_no_verified_type(self):
        response=Mock()
        response.__enter__=Mock(return_value=response);response.__exit__=Mock(return_value=False)
        response.read.return_value=json.dumps({"results":[{"url":"https://t.me/sou261315","title":"官方频道","lookup":"telegram","chat_type":"channel"},{"url":"https://t.me/different","title":"Other"}]}).encode()
        with patch.dict("os.environ",{"MINIAPP_EXTERNAL_SEARCH":"1","TAVILY_API_KEY":"tvly-test"}),patch("server.telegram_public_chat",return_value=([],"",set())) as lookup,patch("server.urlopen",return_value=response) as provider:
            result,_=Catalog(False).external("@sou261315",42,set())
            self.assertEqual([x["id"] for x in result],["sou261315"])
            self.assertNotIn("lookup",result[0]);self.assertNotIn("chat_type",result[0])
            lookup.assert_called_once();provider.assert_called_once()

    def test_catalog_exact_never_spends_external_budget(self):
        items,_=merge_catalog([{"name":"公开频道","link":"https://t.me/sou261315","status":"approved"}],[])
        catalog=Mock()
        self.assertEqual(search_scope(catalog,items,set(),"@sou261315","","auto",42)[0],items)
        self.assertEqual(search_scope(catalog,items,set(),"@sou261315","","external",42)[0],[])
        catalog.external.assert_not_called()

    def test_chinese_text_prioritized_among_relevant(self):
        rows=[{"url":"https://t.me/python_fa","title":"Python Forever","content":"آموزش پایتون"},
              {"url":"https://t.me/python_zh","title":"Python 中文交流","content":"编程技术交流"},
              {"url":"https://t.me/python_ru","title":"Python Portal","content":"Уроки"},
              {"url":"https://t.me/no_match","title":"中文新闻"}]
        results=external_items(rows,set(),"python")
        self.assertEqual(results[0]["id"],"python_zh")
        self.assertNotIn("no_match",[x["id"] for x in results])


class TypeAndRecommendationTests(unittest.TestCase):
    def setUp(self):
        self.items,_=merge_catalog([
            {"name":"工具甲","link":"https://t.me/tool_one","status":"approved","category":"工具"},
            {"name":"工具乙","link":"https://t.me/tool_two","status":"approved","category":"工具"},
            {"name":"交流群","link":"https://t.me/discuss","status":"approved","category":"交流"},
            {"name":"待审核","link":"https://t.me/hidden","status":"pending","category":"交流"},
        ],[])
        self.index=TypeIndex(True)

    def tearDown(self):
        self.index.close()

    def test_all_and_unknown_do_not_probe(self):
        with patch("server.telegram_public_chat") as lookup:
            rows,n=self.index.classify(self.items,"all",set(),42)
            self.assertEqual(n,3);self.assertEqual(rows,self.items)
            rows,n=self.index.classify(self.items,"unknown",set(),42)
            self.assertEqual(len(rows),3)
            lookup.assert_not_called()

    def test_verified_type_selection_cache_and_unknown(self):
        def fake(username):
            if username=="discuss":
                return ([{"url":"https://t.me/discuss"}],"supergroup",{"https://t.me/discuss"})
            if username=="tool_one":
                return ([{"url":"https://t.me/tool_one"}],"channel",{"https://t.me/tool_one"})
            return [],"",set()
        with patch("server.telegram_public_chat",side_effect=fake) as lookup:
            groups,n=self.index.classify(self.items,"supergroup",set(),42)
            channels,_=self.index.classify(self.items,"channel",set(),42)
            unknown,_=self.index.classify(self.items,"unknown",set(),42)
            self.assertEqual([x["id"] for x in groups],["discuss"])
            self.assertEqual([x["id"] for x in channels],["tool_one"])
            self.assertEqual([x["id"] for x in unknown],["tool_two"])
            self.assertEqual(n,1)
            self.assertEqual(lookup.call_count,3)

    def test_alias_blocked_not_returned(self):
        self.index.remember("tool_one","channel",{"https://t.me/old_alias","https://t.me/tool_one"})
        items,n=self.index.classify(self.items,"all",{"https://t.me/old_alias"},42)
        self.assertNotIn("tool_one",[x["id"] for x in items])
        self.assertEqual(n,2)

    def test_disabled_types_never_probe(self):
        self.index.enabled=False
        with patch("server.telegram_public_chat") as lookup:
            self.assertEqual(self.index.classify(self.items,"channel",set(),42),([],3))
            lookup.assert_not_called()

    def test_recommendation_diversity_no_external_or_pending(self):
        rows=recommendations(self.items+[{"name":"外部","category":"其他","source":"external","id":"external"}],2)
        self.assertEqual({x["category"] for x in rows},{"工具","交流"})
        self.assertEqual(len(rows),2)
        self.assertTrue(all(x["source"]=="catalog" for x in rows))


class SearchV18Tests(unittest.TestCase):
    @staticmethod
    def item(name,username,description="",category="其他",source="catalog"):
        return {"name":name,"id":username,"description":description,"category":category,
                "source":source,"link":"https://t.me/"+username}

    @staticmethod
    def response(rows):
        reply=Mock()
        reply.__enter__=Mock(return_value=reply)
        reply.__exit__=Mock(return_value=False)
        reply.read.return_value=json.dumps({"results":rows}).encode()
        return reply

    def test_traditional_simplified_and_mixed_terms(self):
        items=[self.item("Python 教程","pytutorial","软件开发"),
               self.item("新闻速递","news_today"),self.item("開源 軟體","opensource_news")]
        self.assertEqual(query_tokens("Ｐｙｔｈｏｎ教學"),["python","教學"])
        self.assertEqual([i["id"] for i in search_catalog(items,"Python教學")],["pytutorial"])
        self.assertEqual([i["id"] for i in search_catalog(items,"开源软件")],["opensource_news"])
        self.assertEqual([i["id"] for i in search_catalog(items,"新聞")][0],"news_today")

    def test_all_terms_match_across_fields_and_unknown_name_not_split(self):
        rows=[self.item("Python 交流","python_chat","精选教學资料"),
              self.item("Python 新闻","python_news"),self.item("学习教程","study_hub")]
        self.assertEqual([i["id"] for i in search_catalog(rows,"python教程")],["python_chat"])
        self.assertEqual(query_tokens("某个未知软件名称"),["某个未知软件名称"])
        self.assertEqual(search_catalog(rows,"python 不存在"),[])

    def test_short_tokens_and_programming_punctuation(self):
        rows=[self.item("Daily Google JSON","daily_google"),
              self.item("AI、Go、JS","dev_hub"),self.item("人工智能","artificial_intelligence"),
              self.item("C++ 教程","cpp_learn"),self.item("C 语言","c_language")]
        self.assertEqual({i["id"] for i in search_catalog(rows,"AI")},{"dev_hub","artificial_intelligence"})
        for term in ("Go","JS"):
            self.assertEqual([i["id"] for i in search_catalog(rows,term)],["dev_hub"])
        self.assertEqual([i["id"] for i in search_catalog(rows,"C++")],["cpp_learn"])
        self.assertIsNone(search_score(rows[0],"AI"))

    def test_exact_canonical_and_synonyms_do_not_expand_identity(self):
        rows=[self.item("人工智能","ai_news"),self.item("AI 频道","ai_channel")]
        self.assertEqual([i["id"] for i in search_catalog(rows,"@ai_channel")],["ai_channel"])
        self.assertEqual(search_catalog(rows,"@ai_missing"),[])

    def test_explicit_synonym_phrase_and_han_filter(self):
        rows=[self.item("開源專案","openproj"),self.item("Open Source","sourcehub",category="中文工具")]
        self.assertEqual(len(search_catalog(rows,"open source")),2)
        self.assertTrue(has_han_text(rows[0]))
        self.assertFalse(has_han_text(rows[1]))
        self.assertTrue(has_han_text(self.item("Python","pythonnews","中文介绍")))

    def test_external_requires_all_terms_and_chinese_preference(self):
        rows=[{"url":"https://t.me/python_ru","title":"Python Portal"},
              {"url":"https://t.me/python_zh","title":"Python 教學"},
              {"url":"https://t.me/python_en","title":"Python tutorial"},
              {"url":"https://t.me/cooking","title":"Cooking tutorial"}]
        results=external_items(rows,set(),"python 教程")
        self.assertEqual({r["id"] for r in results},{"python_zh","python_en"})
        self.assertEqual(results[0]["id"],"python_zh")

    def test_combined_preserves_catalog_first_and_deduplicates(self):
        local=self.item("Python 教程","local_py")
        external=self.item("Python 中文","external_py",source="external")
        blocked=self.item("Python 被下架","disabled_py",source="external")
        provider=Mock()
        provider.external.return_value=([external,external,dict(local,source="external"),blocked],"")
        rows,note,source,total=search_scope(provider,[local],{blocked["link"]},"python","","combined",42)
        self.assertEqual([i["id"] for i in rows],["local_py","external_py"])
        self.assertEqual((source,total),("combined",1))
        self.assertEqual(provider.external.call_args.args[2],{local["link"],blocked["link"]})

    def test_combined_exact_catalog_or_blocked_skips_external(self):
        item=self.item("频道","approved_one")
        c=Mock()
        self.assertEqual(search_scope(c,[item],set(),"@approved_one","","combined",42)[0],[item])
        self.assertEqual(search_scope(c,[item],{item["link"]},"@approved_one","","combined",42)[0],[])
        c.external.assert_not_called()

    def test_punctuation_and_one_character_do_not_spend_provider(self):
        provider=Mock()
        for q in ("!?", "a","工","https://example.com", "https://t.me/+secret"):
            self.assertEqual(search_scope(provider,[],set(),q,"","combined",42)[0],[])
        provider.external.assert_not_called()

    def test_provider_projection_drops_private_urls_and_raw_extras(self):
        rows=project_provider_rows([{"url":"https://example.com","title":"网页"},
                                    {"url":"https://t.me/+private","title":"私密"},
                                    {"url":"https://t.me/s/publichub/42","title":"Python","content":"a"*800,
                                     "raw_content":"private","score":1,"other":"secret"}])
        self.assertEqual(len(rows),1)
        self.assertEqual(set(rows[0]),{"url","title","content"})
        self.assertEqual(rows[0]["url"],"https://t.me/publichub")
        self.assertEqual(len(rows[0]["content"]),500)

    def test_positive_cache_uses_one_request_and_checks_current_exclusions(self):
        rows=[{"url":"https://t.me/python_zh","title":"Python 中文教程","raw_content":"not cached"}]
        with patch.dict("os.environ",{"MINIAPP_EXTERNAL_SEARCH":"1","TAVILY_API_KEY":"tvly-test"}),patch("server.urlopen",return_value=self.response(rows)) as provider:
            c=Catalog(False)
            self.assertEqual(len(c.external("Python",42,set())[0]),1)
            self.assertEqual(c.external("ＰＹＴＨＯＮ",43,{"https://t.me/python_zh"})[0],[])
            expiry,raw,*_=c.external_cache["python"]
            self.assertGreater(expiry-time.monotonic(),590)
            self.assertNotIn("raw_content",raw[0])
            provider.assert_called_once()
            c.types.close()

    def test_empty_cache_short_lived(self):
        with patch.dict("os.environ",{"MINIAPP_EXTERNAL_SEARCH":"1","TAVILY_API_KEY":"tvly-test"}),patch("server.urlopen",return_value=self.response([])) as provider:
            c=Catalog(False)
            for _ in range(2):self.assertEqual(c.external("python",42,set())[0],[])
            expiry=c.external_cache["python"][0]-time.monotonic()
            self.assertGreater(expiry,80);self.assertLessEqual(expiry,90)
            provider.assert_called_once()
            c.types.close()

    def test_failed_query_and_provider_429_backoff(self):
        failure=HTTPError("https://api.tavily.com/search",429,"limited",None,None)
        with patch.dict("os.environ",{"MINIAPP_EXTERNAL_SEARCH":"1","TAVILY_API_KEY":"tvly-test"}),patch("server.urlopen",side_effect=failure) as provider:
            c=Catalog(False)
            self.assertEqual(c.external("python",42,set())[0],[])
            self.assertEqual(c.external("python",43,set())[0],[])
            self.assertEqual(c.external("music",43,set())[0],[])
            self.assertGreater(c.provider_cooldown_until-time.monotonic(),50)
            provider.assert_called_once()
            c.types.close()

    def test_combined_alias_exclusion_does_not_hide_catalog(self):
        index=TypeIndex(True)
        try:
            a=self.item("已收录","canonical_one")
            alias=self.item("外部别名","canonical_alias",source="external")
            index.remember(alias["id"],"channel",{alias["link"],a["link"]})
            filtered,_=index.classify([a,alias],"all",set(),42,{a["link"]})
            self.assertEqual(filtered,[a])
        finally:index.close()

    def test_later_page_does_not_probe_new_types(self):
        index=TypeIndex(True)
        try:
            item=self.item("群组","maybe_group")
            with patch("server.telegram_public_chat") as lookup:
                self.assertEqual(index.classify([item],"supergroup",set(),42,probe=False),([],1))
                lookup.assert_not_called()
        finally:index.close()


class SearchV22Tests(unittest.TestCase):
    item=staticmethod(SearchV18Tests.item)

    def test_full_catalog_suggestions_beyond_first_page(self):
        items=[self.item("其他资源"+str(i),"other_"+str(i)) for i in range(30)]
        items+=[self.item("Python 开发","python_chinese","编程"),self.item("Python 英文","python_english")]
        self.assertEqual({x["id"] for x in catalog_suggestions(items,set(),"pyth")},{"python_chinese","python_english"})
        self.assertTrue(all("description" not in x for x in catalog_suggestions(items,set(),"pyth")))

    def test_suggestions_only_approved_and_not_blocked(self):
        a=self.item("Python 开发","python_one")
        b=self.item("Python 频道","python_two")
        c=self.item("Python 外部","python_ext",source="external")
        self.assertEqual([x["id"] for x in catalog_suggestions([a,b,c],{b["link"]},"python")],["python_one"])

    def test_typo_hints_not_actual_search_results(self):
        rows=[self.item("Python 教程","python_one"),self.item("Rust 学习","rust_learn")]
        self.assertEqual(search_catalog(rows,"pyhton"),[])
        self.assertEqual(catalog_suggestions(rows,set(),"pyhton")[0]["match"],"spelling")
        self.assertEqual(catalog_suggestions(rows,set(),"pxyhon"),[])
        for a,b in (("pyhton","python"),("pythn","python"),("pythonn","python"),("pythom","python")):
            self.assertTrue(one_edit_apart(a,b))
        self.assertFalse(one_edit_apart("abc","xyz"))

    def test_multi_word_spelling_hint_requires_other_concepts(self):
        rows=[self.item("Python 教程","python_one"),self.item("Python 新闻","python_news")]
        self.assertEqual(search_catalog(rows,"pyhton 教程"),[])
        self.assertEqual([i["id"] for i in catalog_suggestions(rows,set(),"pyhton 教程")],["python_one"])
        self.assertEqual(catalog_suggestions(rows,set(),"pyhton 不存在"),[])

    def test_v24_resource_vocabulary(self):
        rows=[self.item("RSS Productivity","rss_hub"),self.item("開源專案","project_hub")]
        self.assertEqual([x["id"] for x in search_catalog(rows,"订阅 效率")],["rss_hub"])
        self.assertEqual([x["id"] for x in search_catalog(rows,"开源项目")],["project_hub"])
        self.assertEqual(search_catalog(rows,"@rss_hu"),[])

    def test_v24_search_language_variants(self):
        rows=[self.item("日语学习小组","learn_ja_group"),
              self.item("韓語教學","korean_group"),
              self.item("摄影交流社区","photo_group"),
              self.item("安卓手机教程","android_group"),
              self.item("服务器运维","server_group")]
        for terms,expected in (
            (("日语","日語","日文","日本語","Japanese","日語學習"),"learn_ja_group"),
            (("韩语","韓語","韩文","Korean"),"korean_group"),
            (("摄影","攝影","photography"),"photo_group"),
            (("手機","安卓","Android","安卓手機教學"),"android_group"),
            (("服务器","伺服器","server"),"server_group"),
        ):
            for term in terms:
                with self.subTest(term=term):
                    self.assertEqual([x["id"] for x in search_catalog(rows,term)],[expected])

    def test_v24_search_variant_safety_and_suggestions(self):
        a=self.item("日语学习小组","learn_ja_group")
        b=self.item("日本語新聞","japanese_news")
        rows=[a,b]
        self.assertEqual([x["id"] for x in search_catalog(rows,"日語學習")],[a["id"]])
        self.assertEqual(search_catalog(rows,"日語摄影"),[])
        self.assertEqual(search_catalog(rows,"@japanese"),[])
        self.assertEqual([x["id"] for x in catalog_suggestions(rows,{b["link"]},"日語")],[a["id"]])
        catalog=Mock()
        result=search_scope(catalog,rows,{b["link"]},"日語","","catalog",42)
        self.assertEqual(result[0],[a])
        catalog.external.assert_not_called()

    def test_suggestions_do_not_search_identity_or_raw_web_links(self):
        rows=[self.item("Python 教程","python_one")]
        for query in ("@python","https://t.me/python_one","t.me/python_one","python @someone","python https://example.org","x","!","a"*81):
            self.assertEqual(catalog_suggestions(rows,set(),query),[])

    def test_suggestion_cap(self):
        rows=[self.item("Python "+str(i),"python_"+str(i)) for i in range(20)]
        self.assertEqual(len(catalog_suggestions(rows,set(),"python")),6)

    def test_han_auto_search_fallback_after_catalog_text_filter(self):
        a=self.item("Python tutorial","english_python")
        b=self.item("Python 中文教程","chinese_python",source="external")
        catalog=Mock()
        catalog.external.return_value=([b],"")
        result=search_scope(catalog,[a],set(),"python","","auto",42,language="han")
        self.assertEqual(result,([b],"","external",0))
        catalog.external.assert_called_once_with("python",42,{a["link"]})
        catalog.external.reset_mock()
        self.assertEqual(search_scope(catalog,[a],set(),"python","","catalog",42,language="han")[0],[])
        catalog.external.assert_not_called()

    def test_han_auto_exact_identity_never_resurfaces_catalog_resource(self):
        a=self.item("English resource","english_python")
        catalog=Mock()
        self.assertEqual(search_scope(catalog,[a],set(),"@english_python","","auto",42,language="han")[0],[a])
        catalog.external.assert_not_called()


class ReviewTests(unittest.TestCase):
    def test_projection_only_resource_fields(self):
        row={"id":71,"name":"申请","link":"https://t.me/s/Example/1","description":"内容","category":"交流",
             "active":True,"created_at":datetime(2026,12,24,tzinfo=timezone.utc),
             "created_by":987654321,"review_note":"private","reviewed_by":2468}
        result=review_projection([row]*11,2)
        self.assertEqual((len(result["items"]),result["page"],result["has_more"]),(10,2,True))
        item=result["items"][0]
        self.assertEqual((item["id"],item["public_link"]),("71","https://t.me/example"))
        self.assertNotIn("created_by",item);self.assertNotIn("review_note",item);self.assertNotIn("reviewed_by",item)
        self.assertEqual(review_projection([{**row,"link":"https://example.org"}],1)["items"][0]["public_link"],"")

    def test_configured_review_admin_missing_or_invalid(self):
        for value in ("","abc","0","99999999999999999999"):
            with patch.dict("os.environ",{"ADMIN_USER_ID":value}):
                self.assertIsNone(configured_review_admin())
        with patch.dict("os.environ",{"ADMIN_USER_ID":"42"}):
            self.assertEqual(configured_review_admin(),42)


class MiniClickTests(unittest.TestCase):
    def setUp(self):
        self.items,_=merge_catalog([
            {"name":"已收录","link":"https://t.me/approved","status":"approved"},
            {"name":"不展示","link":"https://t.me/blocked","status":"disabled"}],[])

    def test_only_current_catalog_and_dedupe(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"trends.sqlite3"; clicks=MiniClicks(path,True)
            self.assertFalse(clicks.record("blocked",self.items,42))
            self.assertFalse(clicks.record("external",self.items,42))
            self.assertFalse(path.exists())
            self.assertTrue(clicks.record("approved",self.items,42))
            self.assertFalse(clicks.record("approved",self.items,42))
            self.assertTrue(clicks.record("approved",self.items,43))
            self.assertEqual(clicks.top(self.items)[0]["clicks"],2)
            self.assertEqual(MiniClicks(path,True).top(self.items)[0]["clicks"],2)
            self.assertEqual(clicks.top([]),[])
            self.assertEqual(clicks.top([{**self.items[0],"name":"renamed"}]),[])

    def test_disabled_no_write(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"trends.sqlite3";clicks=MiniClicks(path,False)
            self.assertFalse(clicks.record("approved",self.items,42))
            self.assertFalse(path.exists())


class TrendsTests(unittest.TestCase):
    def setUp(self):
        self.items, _ = merge_catalog([
            {"name":"搜搜", "link":"https://t.me/sousou", "status":"approved", "category":"实用工具"},
            {"name":"中文导航", "link":"https://t.me/nav123", "status":"approved", "category":"学习教育"},
        ], [])

    def test_allowlisted_only(self):
        self.assertEqual(hot_term(" PYTHON ", self.items), "Python")
        self.assertEqual(hot_term("学习教育", self.items), "学习教育")
        self.assertEqual(hot_term("alice@example.com", self.items), "")
        self.assertEqual(hot_term("私人聊天内容", self.items), "")

    def test_hot_dedupe_and_threshold(self):
        with tempfile.TemporaryDirectory() as folder:
            store=HotSearch(Path(folder) / "stats.sqlite3", True)
            store.record("Python", self.items, 1)
            store.record("python", self.items, 1)
            store.record("Python", self.items, 2)
            self.assertEqual(store.top(self.items), [])
            store.record("Python", self.items, 3)
            store.record("alice@example.com", self.items, 4)
            self.assertEqual(store.top(self.items), [{"term":"Python","count":3}])
            with store.connect() as conn:
                fields=[row[1] for row in conn.execute("PRAGMA table_info(hot_daily)")]
                self.assertEqual(fields,["day","term","count"])
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM hot_daily").fetchone()[0],1)
            conn.close()

    def test_hot_persistence_and_expired_records(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder) / "stats.sqlite3"
            store=HotSearch(path, True)
            for uid in (1,2,3): store.record("AI", self.items, uid)
            conn=store.connect()
            try:
                with conn:
                    conn.execute("INSERT INTO hot_daily VALUES(date('now','-8 days'),'Python',100)")
                    conn.execute("INSERT INTO hot_daily VALUES(date('now'),'实用工具',5)")
            finally:
                conn.close()
            reopened=HotSearch(path,True)
            self.assertEqual(reopened.top([]), [{"term":"AI","count":3}])
            self.assertEqual(reopened.top(self.items)[0], {"term":"实用工具","count":5})

    def test_disabled_does_not_write(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder) / "stats.sqlite3"
            HotSearch(path,False).record("Python", self.items, 1)
            self.assertFalse(path.exists())

    def test_ranking_only_current_resources(self):
        ranked=rank_resources(self.items, [
            {"name":"搜搜", "link":"https://t.me/SOUSOU", "clicks":5},
            {"name":"搜搜", "link":"https://t.me/sousou/1", "clicks":7},
            {"name":"不同旧名称", "link":"https://t.me/sousou", "clicks":99},
            {"name":"中文导航", "link":"https://t.me/nav123", "clicks":0},
            {"name":"已下架", "link":"https://t.me/disabled", "clicks":100},
        ])
        self.assertEqual([(item["id"],item["clicks"]) for item in ranked],[("sousou",7)])

    def test_ranking_order(self):
        ranked=rank_resources(self.items, [
            {"name":"搜搜","link":"https://t.me/sousou","clicks":3},
            {"name":"中文导航","link":"https://t.me/nav123","clicks":9}
        ])
        self.assertEqual([item["id"] for item in ranked],["nav123","sousou"])


class StubResult:
    def __init__(self, rows):
        self.rows=rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


class StubConn:
    def __init__(self, rows):
        self.rows=rows
        self.calls=[]

    def execute(self, sql, params=()):
        self.calls.append((sql,params))
        return StubResult(self.rows.get(sql,[]))


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.payload={"category":"工具","name":"公开工具频道","link":"https://t.me/s/Tools_Name/12","description":"介绍"}
        self.now=datetime(2026,12,24,tzinfo=timezone.utc)

    def test_notification_fixed_api_host_and_server_recipient(self):
        conn=Mock();response=Mock(status=200);response.read.return_value=b'{"ok":true}'
        conn.getresponse.return_value=response
        with patch.dict("os.environ",{"BOT_TOKEN":TOKEN}),patch("server.HTTPSConnection",return_value=conn) as transport:
            self.assertTrue(send_workflow_notification(42,"审核结果"))
            transport.assert_called_once_with("api.telegram.org",timeout=5)
            args,kwargs=conn.request.call_args
            self.assertEqual(args,("POST","/bot"+TOKEN+"/sendMessage"))
            self.assertEqual(json.loads(kwargs["body"])["chat_id"],42)
            self.assertEqual(json.loads(kwargs["body"])["link_preview_options"],{"is_disabled":True})
            conn.close.assert_called_once()
        with patch("server.HTTPSConnection") as transport:
            self.assertFalse(send_workflow_notification(-1,"审核结果"))
            transport.assert_not_called()

    def test_validate_only_public_telegram_and_exact_fields(self):
        self.assertEqual(workflow.submission_payload(self.payload,telegram_link)[2],"https://t.me/tools_name")
        for data in ({**self.payload,"link":"https://example.org"},{**self.payload,"link":"https://t.me/+private"},{**self.payload,"user_id":42},{**self.payload,"name":"x"},{**self.payload,"category":""}):
            with self.subTest(data=data),self.assertRaises(workflow.WorkflowError):
                workflow.submission_payload(data,telegram_link)

    def fake(self, rules):
        conn=Mock()
        conn.calls=[]
        def execute(sql,params=()):
            conn.calls.append((sql,params))
            for part,rows in rules:
                if part in sql:
                    return StubResult(rows)
            return StubResult([])
        conn.execute.side_effect=execute
        return conn

    def test_submit_pending_audit_and_event(self):
        conn=self.fake([("SELECT id FROM categories",[{"id":3}]),("SELECT id,link FROM resources",[]),
                         ("RETURNING id,status,created_at",[{"id":71,"status":"pending","created_at":self.now}])])
        with patch("resources_workflow.connection",return_value=nullcontext(conn)):
            result=workflow.submit(self.payload,42,telegram_link,set())
        self.assertEqual((result["id"],result["status"]),("71","pending"))
        self.assertTrue(any("LOCK TABLE resources" in sql for sql,_ in conn.calls))
        insert=next(params for sql,params in conn.calls if "INSERT INTO resources" in sql)
        self.assertEqual(insert,(3,"公开工具频道","https://t.me/tools_name","介绍",42))
        self.assertTrue(any("INSERT INTO audit_logs" in sql for sql,_ in conn.calls))
        self.assertTrue(any("INSERT INTO resource_review_events" in sql for sql,_ in conn.calls))

    def test_submit_blocked_duplicate_and_inactive_category(self):
        for rules in ([("SELECT id FROM categories",[])],[("SELECT id FROM categories",[{"id":3}]),("SELECT id,link FROM resources",[{"id":9,"link":"https://t.me/tools_name/7"}])]):
            conn=self.fake(rules)
            with patch("resources_workflow.connection",return_value=nullcontext(conn)),self.assertRaises(workflow.WorkflowError):
                workflow.submit(self.payload,42,telegram_link,set())
            self.assertFalse(any("INSERT INTO" in sql for sql,_ in conn.calls))
        with patch("resources_workflow.connection") as connect,self.assertRaises(workflow.WorkflowError):
            workflow.submit(self.payload,42,telegram_link,{"https://t.me/tools_name"})
        connect.assert_not_called()

    def test_owner_projection_scoped(self):
        conn=self.fake([("WHERE r.created_by=%s",[{"id":71,"name":"名称","link":"https://t.me/tools_name","category":"工具","description":"简介","status":"pending","created_at":self.now,"reviewed_by":999,"review_note":"private","created_by":42}])])
        with patch("resources_workflow.connection",return_value=nullcontext(conn)) as connect:
            data=workflow.owner_view(42,2)
        connect.assert_called_once_with(True)
        self.assertEqual(conn.calls[0][1],(42,11,10))
        self.assertNotIn("review_note",data["items"][0]);self.assertNotIn("created_by",data["items"][0])

    def test_approval_disabled_before_db(self):
        with patch("resources_workflow.connection") as connect, self.assertRaises(workflow.WorkflowError) as exc:
            workflow.review({"id":"71","decision":"approved","note":""},42,telegram_link,set(),False,Mock())
        self.assertEqual(exc.exception.status,403);connect.assert_not_called()

    def test_reject_pending_and_audits(self):
        row={"id":71,"created_by":99,"directory_id":None}
        conn=self.fake([("FOR UPDATE",[row]),("RETURNING id",[{"id":71}])])
        with patch("resources_workflow.connection",return_value=nullcontext(conn)):
            result=workflow.review({"id":"71","decision":"rejected","note":"链接不符"},42,telegram_link,set(),False,Mock())
        self.assertEqual((result["status"],result["_notify_user"]),("rejected",99))
        update=next(sql for sql,_ in conn.calls if "UPDATE resources" in sql)
        self.assertIn("status='pending'",update)
        self.assertTrue(any("INSERT INTO resource_review_events" in sql for sql,_ in conn.calls))
        self.assertTrue(any("INSERT INTO audit_logs" in sql for sql,_ in conn.calls))

    def test_approval_verification_and_conditional_update(self):
        row={"id":71,"link":"https://t.me/tools_name","category_id":3,"created_by":99,"directory_id":None}
        conn=self.fake([("SELECT link FROM resources",[row]),("FOR UPDATE",[row]),("SELECT id FROM categories",[{"id":3}]),
                       ("SELECT id,link FROM resources",[row]),("RETURNING id",[{"id":71}])])
        verify=Mock(return_value=([{"url":"https://t.me/tools_name"}],"channel",{"https://t.me/tools_name"}))
        with patch("resources_workflow.connection",return_value=nullcontext(conn)):
            result=workflow.review({"id":"71","decision":"approved","note":""},42,telegram_link,set(),True,verify)
        self.assertEqual(result["status"],"approved");verify.assert_called_once_with("tools_name")
        self.assertTrue(any("UPDATE resources" in sql for sql,_ in conn.calls))
        verify.return_value=([],"",set());conn.calls.clear()
        with patch("resources_workflow.connection",return_value=nullcontext(conn)),self.assertRaises(workflow.WorkflowError):
            workflow.review({"id":"71","decision":"approved","note":""},42,telegram_link,set(),True,verify)
        self.assertFalse(any("UPDATE resources" in sql for sql,_ in conn.calls))

    def test_report_maps_published_directory_id_and_dedupes(self):
        data={"id":"tools_name","reason":"broken_link","details":"链接打不开"}
        resource={"id":71,"link":"https://t.me/tools_name","status":"approved","directory_id":17,"active":True}
        for existing in ([],[{"id":9,"status":"pending"}]):
            conn=self.fake([("FOR SHARE OF r",[resource]),("SELECT id,status FROM resource_reports",existing),
                            ("RETURNING id,status",[{"id":18,"status":"pending"}])])
            with patch("resources_workflow.connection",return_value=nullcontext(conn)):
                result=workflow.create_report(data,42,telegram_link)
            self.assertEqual(result["duplicate"],bool(existing))
            self.assertTrue(any(params==("17",42) for _,params in conn.calls))
            self.assertEqual(any("INSERT INTO resource_reports" in sql for sql,_ in conn.calls),not bool(existing))
        conn=self.fake([("FOR SHARE OF r",[{**resource,"directory_id":None}])])
        with patch("resources_workflow.connection",return_value=nullcontext(conn)),self.assertRaises(workflow.WorkflowError):
            workflow.create_report(data,42,telegram_link)
        self.assertFalse(any("INSERT INTO" in sql for sql,_ in conn.calls))

    def test_resolve_report_only_active_and_audit(self):
        conn=self.fake([("RETURNING id,reporter_user_id",[{"id":9,"reporter_user_id":99}])])
        with patch("resources_workflow.connection",return_value=nullcontext(conn)):
            result=workflow.resolve_report({"id":"9","decision":"resolved","note":"已核查"},42)
        self.assertEqual(result["status"],"resolved")
        self.assertIn("status IN ('pending','in_review')",conn.calls[0][0])
        self.assertTrue(any("INSERT INTO audit_logs" in sql for sql,_ in conn.calls))

    def test_inventory_admin_projection_and_bound_parameters(self):
        row={"id":71,"name":"已批准工具","link":"https://t.me/tools_name/3","status":"approved","category":"工具","active":True,"created_at":self.now,"created_by":99,"review_note":"secret"}
        conn=self.fake([("FROM resources r",[row,{**row,"id":72,"link":"https://example.org","status":"disabled"}])])
        with patch("resources_workflow.connection",return_value=nullcontext(conn)) as connect:
            d=workflow.inventory_view(2,"approved","@tools_name",telegram_link)
        connect.assert_called_once_with(True)
        self.assertEqual(conn.calls[0][1],("approved","approved","tools_name","tools_name","tools_name","tools_name",11,10))
        self.assertEqual(d["items"][0]["link"],"https://t.me/tools_name")
        self.assertEqual(d["items"][1]["link"],"")
        self.assertNotIn("created_by",d["items"][0]);self.assertNotIn("review_note",d["items"][0])
        self.assertFalse(any("INSERT" in sql or "UPDATE" in sql for sql,_ in conn.calls))

    def test_inventory_invalid_filter_no_connection(self):
        with patch("resources_workflow.connection") as connect:
            for params in ((0,"all",""),(1,"unknown",""),(1,"all","x"*81)):
                with self.assertRaises(ValueError):workflow.inventory_view(*params,telegram_link)
            connect.assert_not_called()



class CommerceTests(unittest.TestCase):
    @staticmethod
    def order(id_num=7):
        return {"id":id_num,"merchant_name":"测试商家","plan_name":"套餐",
                "amount_usdt":Decimal("9.990000"),"status":"pending_review",
                "ad_status":None,"created_at":datetime(2026,12,23,tzinfo=timezone.utc),
                "starts_at":None,"expires_at":None,
                "payment_txid":"private","payment_proof_file_id":"private",
                "user_id":999,"review_note":"private","username":"private"}

    def test_exact_decimal_amount(self):
        self.assertEqual(amount_text(Decimal("150.000000")),"150")
        self.assertEqual(amount_text(Decimal("0.000001")),"0.000001")
        self.assertEqual(amount_text(Decimal("0.00")),"0")
        self.assertEqual(amount_text(Decimal("9.990000")),"9.99")

    def test_only_active_plans_and_own_merchant(self):
        conn=StubConn({
            PLANS_SQL:[{"code":"test","name":"套餐","amount_usdt":Decimal("3.00"),
                        "duration_days":7,"description":"测试"}],
            MERCHANT_SQL:[{"display_name":"商家本人","contact_username":"private","telegram_user_id":42}],
        })
        result=read_commerce(conn,42)
        self.assertIn("is_active IS TRUE",conn.calls[0][0])
        self.assertIn("telegram_user_id = %s",conn.calls[1][0])
        self.assertEqual(conn.calls[1][1],(42,))
        self.assertEqual(result["merchant"],{"display_name":"商家本人"})
        self.assertEqual(result["plans"][0]["amount_usdt"],"3")

    def test_orders_are_owner_scoped_and_exclude_test(self):
        conn=StubConn({ORDERS_SQL:[self.order(i) for i in range(11)]})
        data=read_orders(conn,42,2)
        self.assertIn("o.user_id = %s",conn.calls[0][0])
        self.assertIn("o.is_test_order IS FALSE",conn.calls[0][0])
        self.assertEqual(conn.calls[0][1],(42,11,10))
        self.assertEqual(len(data["items"]),10)
        self.assertTrue(data["has_more"])
        self.assertEqual(data["page"],2)

    def test_order_projection_does_not_include_sensitive_fields(self):
        view=order_view(self.order())
        self.assertEqual(view["id"],"7")
        self.assertEqual(view["amount_usdt"],"9.99")
        self.assertEqual(view["created_at"],"2026-12-23T00:00:00+00:00")
        for key in ("user_id","username","payment_txid","payment_proof_file_id","review_note"):
            self.assertNotIn(key,view)

    def test_no_orders_is_empty_not_an_error(self):
        result=read_orders(StubConn({}),42,1)
        self.assertEqual(result["items"],[])
        self.assertFalse(result["has_more"])

    def test_configured_bot_link_requires_username(self):
        with patch.dict("os.environ",{"MINIAPP_BOT_USERNAME":"@TestExampleBot"}):
            self.assertEqual(configured_bot_link(),"https://t.me/testexamplebot")
        with patch.dict("os.environ",{"MINIAPP_BOT_USERNAME":"https://evil.com/bot"}):
            self.assertEqual(configured_bot_link(),"")

    def test_invalid_page(self):
        with self.assertRaises(ValueError):
            read_orders(StubConn({}),42,0)

    def test_order_filter_is_bound_and_applied_before_pagination(self):
        conn=StubConn({FILTERED_ORDERS_SQL:[self.order()]})
        result=read_orders(conn,42,3,"pending_review")
        self.assertEqual(conn.calls[0],(FILTERED_ORDERS_SQL,(42,"pending_review",11,20)))
        self.assertIn("o.status = %s",FILTERED_ORDERS_SQL)
        self.assertIn("o.user_id = %s",FILTERED_ORDERS_SQL)
        self.assertIn("o.is_test_order IS FALSE",FILTERED_ORDERS_SQL)
        self.assertEqual(result["status"],"pending_review")

    def test_bad_order_status_does_not_query(self):
        conn=StubConn({})
        with self.assertRaises(ValueError):
            read_orders(conn,42,1,"approved' OR TRUE")
        self.assertEqual(conn.calls,[])

    def test_order_detail_owner_and_test_scoped(self):
        row={**self.order(),"resource_link":"https://t.me/example","description":"介绍",
             "proof_present":True,"reference_present":False}
        conn=StubConn({ORDER_DETAIL_SQL:[row]})
        detail=read_order_detail(conn,42,7)
        self.assertEqual(conn.calls[0],(ORDER_DETAIL_SQL,(42,7)))
        self.assertIn("o.id = %s",ORDER_DETAIL_SQL)
        self.assertIn("o.user_id = %s",ORDER_DETAIL_SQL)
        self.assertIn("o.is_test_order IS FALSE",ORDER_DETAIL_SQL)
        self.assertTrue(detail["proof_present"])
        self.assertFalse(detail["reference_present"])
        self.assertEqual(detail["description"],"介绍")
        for key in ("payment_txid","payment_proof_file_id","username","user_id","review_note"):
            self.assertNotIn(key,detail)

    def test_missing_order_detail_is_not_returned(self):
        self.assertIsNone(read_order_detail(StubConn({}),42,7))
        conn=StubConn({})
        for invalid in (0,-1,9223372036854775808):
            with self.assertRaises(ValueError):
                read_order_detail(conn,42,invalid)
        self.assertEqual(conn.calls,[])

    def test_admin_counts_and_filtered_order_list(self):
        conn=StubConn({ADMIN_COUNTS_SQL:[{"status":"pending_review","count":3},{"status":"expired","count":2}],
                       ADMIN_FILTERED_ORDERS_SQL:[self.order()]})
        view=read_admin_orders(conn,2,"pending_review")
        self.assertEqual(view["total"],5)
        self.assertEqual(view["counts"]["pending_review"],3)
        self.assertEqual(view["counts"]["approved"],0)
        self.assertEqual(conn.calls[1],(ADMIN_FILTERED_ORDERS_SQL,("pending_review",11,10)))
        self.assertIn("is_test_order IS FALSE",ADMIN_COUNTS_SQL)
        self.assertIn("o.is_test_order IS FALSE",ADMIN_FILTERED_ORDERS_SQL)
        for key in ("payment_txid","user_id","username","review_note","resource_link"):
            self.assertNotIn(key,view["items"][0])

    def test_admin_empty_counts_and_invalid_filter(self):
        conn=StubConn({})
        result=read_admin_orders(conn,1)
        self.assertEqual(result["total"],0)
        self.assertEqual(result["items"],[])
        self.assertEqual(conn.calls[1],(ADMIN_ORDERS_SQL,(11,0)))
        conn=StubConn({})
        with self.assertRaises(ValueError):
            read_admin_orders(conn,1,"unknown")
        self.assertEqual(conn.calls,[])


class OperationsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/"stats.sqlite3"
        self.day=date(2026,12,24)

    def tearDown(self):
        self.tmp.cleanup()

    def test_disabled_metrics_do_not_create_file(self):
        m=ops.OperationsMetrics(self.path,False)
        m.record_open(123456789,TOKEN)
        m.record(search_requests=1)
        self.assertFalse(self.path.exists())
        self.assertEqual(m.snapshot(7)["state"],"disabled")

    def test_daily_unique_accounts_across_restart_and_today(self):
        with patch("operations.utc_day",return_value=self.day):
            m=ops.OperationsMetrics(self.path,True)
            self.assertEqual(m.snapshot(7)["state"],"not_started")
            m.record_open(123456789,TOKEN)
            m.record_open(123456789,TOKEN)
            # Recreated object simulates process restart; disk dedupe survives.
            n=ops.OperationsMetrics(self.path,True)
            n.record_open(123456789,TOKEN)
            n.record_open(987654321,TOKEN)
            n.record(search_requests=1,zero_results=1)
            view=n.snapshot(7)
            self.assertEqual(view["days"][0]["accounts"],2)
            self.assertEqual(view["totals"]["catalog_loads"],4)
            self.assertEqual(view["totals"]["search_requests"],1)
            self.assertEqual(view["totals"]["zero_results"],1)
            self.assertEqual(view["started_on"],self.day.isoformat())
            self.assertNotIn("fingerprint",json.dumps(view))
        with patch("operations.utc_day",return_value=self.day+timedelta(days=1)):
            n.record_open(123456789,TOKEN)
            view=n.snapshot(7)
            self.assertEqual([d["accounts"] for d in view["days"]],[2,1])
            self.assertEqual(view["totals"]["account_days"],3)

    def test_daily_pseudonyms_change_and_no_raw_identifiers(self):
        m=ops.OperationsMetrics(self.path,True)
        for delta in (0,1):
            with patch("operations.utc_day",return_value=self.day+timedelta(days=delta)):
                m.record_open(987654321,TOKEN)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            records=conn.execute("SELECT day,fingerprint FROM ops_daily_accounts ORDER BY day").fetchall()
        self.assertEqual(len(records),2)
        self.assertNotEqual(records[0][1],records[1][1])
        self.assertTrue(all(len(row[1])==64 for row in records))
        raw=self.path.read_bytes()
        self.assertNotIn(b"987654321",raw)
        self.assertNotIn(TOKEN.encode(),raw)

    def test_retention_prunes_old_counters_and_pseudonyms(self):
        m=ops.OperationsMetrics(self.path,True)
        with patch("operations.utc_day",return_value=self.day-timedelta(days=31)):
            m.record_open(42,TOKEN)
            m.record(search_requests=1)
        with patch("operations.utc_day",return_value=self.day):
            m.record_open(42,TOKEN)
            result=m.snapshot(30)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            self.assertEqual(conn.execute("SELECT DISTINCT day FROM ops_daily").fetchall(),[(self.day.isoformat(),)])
            self.assertEqual(conn.execute("SELECT DISTINCT day FROM ops_daily_accounts").fetchall(),[(self.day.isoformat(),)])
        self.assertEqual(result["totals"]["search_requests"],0)
        self.assertEqual(result["totals"]["account_days"],1)

    def test_counters_are_allowlisted_and_window_validated(self):
        m=ops.OperationsMetrics(self.path,True)
        for args in ({"raw_query":1},{"catalog_loads":1},{"search_requests":-1},{"provider_requests":2}):
            with self.assertRaises(ValueError):
                m.record(**args)
        for window in (0,31,True):
            with self.assertRaises(ValueError):
                m.snapshot(window)
        self.assertFalse(self.path.exists())

    def test_snapshot_read_only_on_existing_legacy_stats_file(self):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("CREATE TABLE hot_daily(day TEXT,term TEXT,count INTEGER)")
        m=ops.OperationsMetrics(self.path,True)
        self.assertEqual(m.snapshot(7)["state"],"not_started")
        self.assertEqual(ops.mini_click_snapshot(self.path,True,7)["state"],"not_started")
        with closing(sqlite3.connect(self.path)) as conn, conn:
            names=conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            self.assertEqual(names,[("hot_daily",)])

    def test_mini_click_aggregation_is_historical_count_not_users(self):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("CREATE TABLE mini_click_daily(day TEXT,link TEXT,name TEXT,count INTEGER)")
            conn.executemany("INSERT INTO mini_click_daily VALUES(?,?,?,?)",
                [(self.day.isoformat(),"https://t.me/exa1","A",4),
                 (self.day.isoformat(),"https://t.me/exa2","B",5),
                 ((self.day-timedelta(days=7)).isoformat(),"old","old",99)])
        with patch("operations.utc_day",return_value=self.day):
            report=ops.mini_click_snapshot(self.path,True,7)
            self.assertEqual(report["total"],9)
            self.assertEqual(report["days"][-1]["count"],9)
            self.assertEqual(ops.mini_click_snapshot(self.path,False,7)["state"],"disabled")
            self.assertIsNone(ops.mini_click_snapshot(self.path,False,7)["total"])

    def test_corrupt_local_stats_fail_open_and_report_unavailable(self):
        self.path.write_bytes(b"not sqlite")
        m=ops.OperationsMetrics(self.path,True)
        m.record(search_requests=1)
        self.assertEqual(m.snapshot(7)["state"],"unavailable")
        self.assertEqual(ops.mini_click_snapshot(self.path,True,7)["state"],"unavailable")

    def test_database_aggregate_only_real_orders_and_ads(self):
        conn=StubConn({
            ops.ACCOUNT_SQL:[{"total":25,"recent":6}],
            ops.RESOURCE_SQL:[{"status":"approved","count":7},{"status":"pending","count":2}],
            ops.REPORT_SQL:[{"status":"in_review","count":1}],
            ops.ORDER_SQL:[{"status":"awaiting_payment","count":1}],
            ops.AD_SQL:[{"status":"published","count":2}],
            ops.PLAN_SQL:[{"count":3}],ops.CATEGORY_SQL:[{"count":4}],
            ops.BOT_DAY_SQL:[{"day":self.day}],
            ops.BOT_CLICK_SQL:[{"day":self.day,"count":5}],
        })
        db=ops.read_database_overview(conn,7)
        self.assertEqual(db["bot_accounts"],{"total":25,"seen_7d":6})
        self.assertEqual(db["resources"]["total"],9)
        self.assertEqual(db["resources"]["counts"]["disabled"],0)
        self.assertEqual(db["orders"]["total"],1)
        self.assertEqual(db["bot_clicks"]["total"],5)
        self.assertEqual(len(db["bot_clicks"]["days"]),7)
        self.assertEqual(conn.calls[-1],(ops.BOT_CLICK_SQL,(6,)))
        self.assertIn("is_test_order IS FALSE",ops.ORDER_SQL)
        self.assertIn("is_test_order IS FALSE",ops.AD_SQL)
        self.assertNotIn("payment",json.dumps(db).replace("awaiting_payment",""))
        self.assertNotIn("telegram_user_id",json.dumps(db))
        self.assertNotIn("amount_usdt",json.dumps(db))

    def test_database_unknown_status_and_invalid_window(self):
        self.assertEqual(ops.grouped([{"status":"future","count":3}],("pending",)),{"counts":{"pending":0,"other":3},"total":3})
        conn=StubConn({})
        with self.assertRaises(ValueError):
            ops.read_database_overview(conn,1)
        self.assertEqual(conn.calls,[])

    def test_provider_attempt_cache_and_failure_counts(self):
        rows=[{"url":"https://t.me/python_zh","title":"Python 中文教程"}]
        with patch.dict("os.environ",{"MINIAPP_EXTERNAL_SEARCH":"1","TAVILY_API_KEY":"tvly-test"}):
            catalog=Catalog(False);catalog.ops=ops.OperationsMetrics(self.path,True)
            try:
                with patch("server.urlopen",return_value=SearchV18Tests.response(rows)) as provider:
                    catalog.external("Python",42,set())
                    catalog.external("PYTHON",43,set())
                    provider.assert_called_once()
                with patch("server.urlopen",side_effect=HTTPError("https://api.tavily.com/search",429,"limit",None,None)) as provider:
                    catalog.external("music",42,set())
                    catalog.external("music",42,set())
                    catalog.external("game",43,set())
                    provider.assert_called_once()
                totals=catalog.ops.snapshot(7)["totals"]
                self.assertEqual((totals["provider_requests"],totals["provider_errors"],totals["cache_hits"]),(2,1,1))
            finally:catalog.types.close()

    def test_overview_keeps_partial_data_if_postgres_unavailable(self):
        catalog=Catalog(False);catalog.ops=ops.OperationsMetrics(self.path,True)
        catalog.clicks.path=self.path
        try:
            with patch("server.ops.database_overview",side_effect=RuntimeError),patch.object(catalog,"read",return_value=([],set())):
                result=catalog.overview(7,42,True)
            self.assertIsNone(result["database"])
            self.assertEqual(result["visible"]["total"],0)
            self.assertEqual(result["miniapp"]["state"],"not_started")
            self.assertTrue(result["settings"]["admin_only"])
        finally:catalog.types.close()

    def test_beta_activity_counts_only_allowlist_and_dedupes_across_days(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"stats.sqlite3";metrics=ops.OperationsMetrics(path,True)
            today=date(2026,12,24)
            with patch("operations.utc_day",return_value=today-timedelta(days=1)):
                metrics.record_open(51,TOKEN)
                metrics.record_open(42,TOKEN)
            with patch("operations.utc_day",return_value=today):
                metrics.record_open(51,TOKEN)
                metrics.record_open(52,TOKEN)
                metrics.record_open(99,TOKEN)
                self.assertEqual(metrics.beta_activity(frozenset({51,52,53}),TOKEN),{"state":"ok","opened_7d":2})
                self.assertEqual(metrics.beta_activity(frozenset({51,52}),"wrong"),{"state":"ok","opened_7d":0})
            self.assertEqual(metrics.beta_activity(frozenset(),TOKEN)["state"],"not_configured")

    def test_beta_activity_missing_or_disabled_never_creates_db(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"missing.sqlite3"
            self.assertEqual(ops.OperationsMetrics(path,True).beta_activity(frozenset({51}),TOKEN)["state"],"not_started")
            self.assertEqual(ops.OperationsMetrics(path,False).beta_activity(frozenset({51}),TOKEN)["state"],"disabled")
            self.assertFalse(path.exists())


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.server = AppServer(("127.0.0.1", 0), TOKEN, Catalog(True))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def get(self, path, header=""):
        with urlopen(Request(self.base+path, headers={"X-Telegram-Init-Data":header}), timeout=3) as res:
            return json.loads(res.read())

    def test_demo_catalog_and_search(self):
        data=self.get("/api/catalog")
        self.assertTrue(data["demo"])
        self.assertEqual(data["total"], 2)
        q=urlencode({"q":"搜搜","page":1})
        self.assertEqual(self.get("/api/search?"+q)["total"], 2)

    def test_scoped_search_and_version(self):
        data=self.get("/api/search?"+urlencode({"q":"搜搜","scope":"catalog"}))
        self.assertEqual((data["scope"],data["resolved_source"],data["catalog_total"]),("catalog","catalog",2))
        data=self.get("/api/search?"+urlencode({"q":"搜搜","scope":"external"}))
        self.assertEqual((data["total"],data["resolved_source"],data["catalog_total"]),(0,"external",2))
        self.assertEqual(self.get("/health")["version"],"2.4")
        with self.assertRaises(HTTPError) as e:
            self.get("/api/search?scope=invalid")
        self.assertEqual(e.exception.code,400)

    def test_combined_demo_and_han_filter(self):
        data=self.get("/api/search?"+urlencode({"q":"搜搜","scope":"combined","language":"han"}))
        self.assertEqual(data["resolved_source"],"combined")
        self.assertEqual(data["visible_catalog"],2)
        self.assertEqual(data["visible_external"],0)
        self.assertEqual(data["page_count"],1)
        self.assertEqual(data["language"],"han")

    def test_mixed_search_pagination_counts_and_text_filter(self):
        self.server.catalog.demo=False
        auth=signed(auth_date=str(int(time.time())))
        local=[SearchV18Tests.item("Python 中文教程","local_one")]
        external=[SearchV18Tests.item("Python 教程","external_"+str(i),source="external") for i in range(10)]
        external.append(SearchV18Tests.item("Python tutorial","english_hub",source="external"))
        with patch.object(self.server.catalog,"read",return_value=(local,set())),patch.object(self.server.catalog,"external",return_value=(external,"")):
            data=self.get("/api/search?"+urlencode({"q":"python","scope":"combined","language":"han","page":1}),auth)
            self.assertEqual((data["total"],data["visible_catalog"],data["visible_external"],data["page_count"]),(11,1,10,2))
            self.assertEqual(len(data["items"]),10)
            self.assertEqual(data["items"][0]["id"],"local_one")
            data=self.get("/api/search?"+urlencode({"q":"python","scope":"combined","language":"han","page":2}),auth)
            self.assertEqual(len(data["items"]),1)
            self.assertFalse(data["has_more"])

    def test_invalid_language_and_duplicate_search_parameters(self):
        for path in ("/api/search?language=invalid","/api/search?scope=auto&scope=combined","/api/search?unknown=1"):
            with self.assertRaises(HTTPError) as exc:
                self.get(path)
            self.assertEqual(exc.exception.code,400)

    def test_saved_checks_current_catalog(self):
        data = self.get("/api/saved?ids=sou261315,removed")
        self.assertEqual([item["id"] for item in data["items"]], ["sou261315"])

    def test_production_rejects_unsigned(self):
        self.server.catalog.demo=False
        with self.assertRaises(HTTPError) as exc:
            self.get("/api/catalog")
        self.assertEqual(exc.exception.code,401)

    def test_invalid_page(self):
        with self.assertRaises(HTTPError) as exc:
            self.get("/api/search?page=0")
        self.assertEqual(exc.exception.code,400)

    def test_demo_trends_are_empty(self):
        data=self.get("/api/trends")
        self.assertTrue(data["demo"])
        self.assertEqual(data["ranking"],[])
        self.assertEqual(data["hot"],[])
        self.assertIn("演示",data["hot_notice"])

    def test_production_trends_auth_required(self):
        self.server.catalog.demo=False
        with self.assertRaises(HTTPError) as exc:
            self.get("/api/trends")
        self.assertEqual(exc.exception.code,401)

    def test_preview_commerce_no_fake_data(self):
        plans=self.get("/api/commerce")
        self.assertTrue(plans["demo"])
        self.assertEqual(plans["plans"],[])
        self.assertIsNone(plans["merchant"])
        orders=self.get("/api/orders")
        self.assertTrue(orders["demo"])
        self.assertEqual(orders["items"],[])

    def test_production_commerce_requires_auth(self):
        self.server.catalog.demo=False
        for path in ("/api/commerce","/api/orders"):
            with self.subTest(path=path), self.assertRaises(HTTPError) as exc:
                self.get(path)
            self.assertEqual(exc.exception.code,401)

    def test_orders_use_signed_identity(self):
        self.server.catalog.demo=False
        auth=signed(auth_date=str(int(time.time())))
        with patch("server.database_view",return_value={"items":[],"demo":False}) as db:
            self.get("/api/orders?page=2",auth)
            db.assert_called_once_with(42,2)
            self.get("/api/commerce",auth)
            self.assertEqual(db.call_args.args,(42,None))

    def test_filtered_order_endpoint_uses_verified_id(self):
        self.server.catalog.demo=False
        auth=signed(auth_date=str(int(time.time())))
        with patch("server.database_view",return_value={"items":[]}) as db:
            self.get("/api/orders?page=2&status=expired",auth)
            db.assert_called_once_with(42,2,"expired")
        with patch("server.database_view") as db:
            for path in ("/api/orders?status=nope","/api/orders?status=approved&status=expired"):
                with self.assertRaises(HTTPError) as exc:
                    self.get(path,auth)
                self.assertEqual(exc.exception.code,400)
            db.assert_not_called()

    def test_order_detail_auth_and_owner_scope(self):
        self.server.catalog.demo=False
        auth=signed(auth_date=str(int(time.time())))
        with patch("server.database_order_detail",return_value={"id":"7"}) as db:
            with self.assertRaises(HTTPError) as exc:
                self.get("/api/order?order_id=7")
            self.assertEqual(exc.exception.code,401)
            db.assert_not_called()
            self.assertEqual(self.get("/api/order?order_id=7",auth)["item"]["id"],"7")
            db.assert_called_once_with(42,7)

    def test_order_detail_invalid_and_missing(self):
        self.server.catalog.demo=False
        auth=signed(auth_date=str(int(time.time())))
        with patch("server.database_order_detail",return_value=None) as db:
            for query in ("order_id=0","order_id=9223372036854775808","order_id=7&user_id=99",
                          "order_id=7&order_id=8","order_id=-1"):
                with self.assertRaises(HTTPError) as exc:
                    self.get("/api/order?"+query,auth)
                self.assertEqual(exc.exception.code,400)
            db.assert_not_called()
            with self.assertRaises(HTTPError) as exc:
                self.get("/api/order?order_id=7",auth)
            self.assertEqual(exc.exception.code,404)

    def test_admin_orders_requires_admin_even_when_public_enabled(self):
        self.server.catalog.demo=False
        self.server.admin_only_id=None
        self.server.review_admin_id=999
        auth=signed(auth_date=str(int(time.time())))
        with patch("server.database_admin_orders") as db:
            for header,code in (("",401),(auth,403)):
                with self.assertRaises(HTTPError) as exc:
                    self.get("/api/admin/orders",header)
                self.assertEqual(exc.exception.code,code)
            db.assert_not_called()
        self.server.review_admin_id=42
        with patch("server.database_admin_orders",return_value={"items":[],"total":0,"counts":{}}) as db:
            self.get("/api/admin/orders?page=2&status=pending_review",auth)
            db.assert_called_once_with(2,"pending_review")

    def test_demo_order_details_and_admin_never_use_database(self):
        with patch("server.database_order_detail") as detail,patch("server.database_admin_orders") as admin:
            for path,code in (("/api/order?order_id=7",404),("/api/admin/orders",403)):
                with self.assertRaises(HTTPError) as exc:
                    self.get(path)
                self.assertEqual(exc.exception.code,code)
            detail.assert_not_called()
            admin.assert_not_called()

    def test_operations_endpoint_denies_demo_unsigned_and_other_user(self):
        auth=signed(auth_date=str(int(time.time())))
        with patch.object(self.server.catalog,"overview") as db:
            with self.assertRaises(HTTPError) as exc:
                self.get("/api/admin/overview")
            self.assertEqual(exc.exception.code,403)
            self.server.catalog.demo=False
            self.server.admin_only_id=None
            self.server.review_admin_id=999
            for header,code in (("",401),(auth,403)):
                with self.assertRaises(HTTPError) as exc:
                    self.get("/api/admin/overview",header)
                self.assertEqual(exc.exception.code,code)
            db.assert_not_called()

    def test_operations_endpoint_admin_window_and_no_overrides(self):
        self.server.catalog.demo=False
        self.server.review_admin_id=42
        self.server.admin_only_id=42
        auth=signed(auth_date=str(int(time.time())))
        with patch.object(self.server.catalog,"overview",return_value={"days":30}) as view:
            self.assertEqual(self.get("/api/admin/overview?days=30",auth)["days"],30)
            view.assert_called_once_with(30,42,True)
            for path in ("/api/admin/overview?days=0","/api/admin/overview?days=7&days=30","/api/admin/overview?user_id=99","/api/admin/overview?days="):
                with self.assertRaises(HTTPError) as exc:
                    self.get(path,auth)
                self.assertEqual(exc.exception.code,400)
            view.assert_called_once()

    def test_authenticated_catalog_and_first_page_search_record_aggregate(self):
        self.server.catalog.demo=False
        auth=signed(auth_date=str(int(time.time())))
        with tempfile.TemporaryDirectory() as tmp:
            self.server.catalog.ops=ops.OperationsMetrics(Path(tmp)/"ops.sqlite3",True)
            item=SearchV18Tests.item("Python 教程","python_one")
            with patch.object(self.server.catalog,"read",return_value=([item],set())):
                self.get("/api/catalog",auth)
                self.get("/api/catalog",auth)
                self.get("/api/search?q=python&scope=catalog",auth)
                self.get("/api/search?q=python&scope=catalog&page=2",auth)
                self.get("/api/search?q=missing&scope=catalog",auth)
                self.get("/api/search?scope=catalog",auth)
            metrics=self.server.catalog.ops.snapshot(7)
            self.assertEqual(metrics["days"][-1]["accounts"],1)
            self.assertEqual(metrics["totals"]["catalog_loads"],2)
            self.assertEqual(metrics["totals"]["search_requests"],2)
            self.assertEqual(metrics["totals"]["zero_results"],1)
            self.assertTrue(self.get("/health")["ops_stats"])

    def test_client_cannot_override_user_id(self):
        self.server.catalog.demo=False
        auth=signed(auth_date=str(int(time.time())))
        with patch("server.database_view") as db:
            for path in ("/api/commerce?user_id=999","/api/orders?user_id=999"):
                with self.subTest(path=path), self.assertRaises(HTTPError) as exc:
                    self.get(path,auth)
                self.assertEqual(exc.exception.code,400)
            db.assert_not_called()

    def test_admin_only_rejects_non_admin_before_db(self):
        self.server.catalog.demo=False
        self.server.admin_only_id=999
        auth=signed(auth_date=str(int(time.time())))
        with patch("server.database_view") as db:
            with patch.object(self.server.catalog,"read") as catalog_read:
                for path in ("/api/catalog","/api/search","/api/saved","/api/trends","/api/commerce","/api/orders"):
                    with self.subTest(path=path), self.assertRaises(HTTPError) as exc:
                        self.get(path,auth)
                    self.assertEqual(exc.exception.code,403)
                db.assert_not_called()
                catalog_read.assert_not_called()

    def test_admin_only_allows_signed_admin(self):
        self.server.catalog.demo=False
        self.server.admin_only_id=42
        auth=signed(auth_date=str(int(time.time())))
        with patch("server.database_view",return_value={"items":[],"demo":False}) as db:
            self.get("/api/orders",auth)
            db.assert_called_once_with(42,1)
        self.assertTrue(self.get("/health")["admin_only"])

    def test_admin_only_unsigned_remains_401(self):
        self.server.catalog.demo=False
        self.server.admin_only_id=42
        with self.assertRaises(HTTPError) as exc:
            self.get("/api/catalog")
        self.assertEqual(exc.exception.code,401)

    def post_click(self, data, header=""):
        with urlopen(Request(self.base+"/api/click",data=json.dumps(data).encode(),
                             headers={"Content-Type":"application/json","X-Telegram-Init-Data":header},method="POST"),timeout=3) as response:
            return json.loads(response.read())

    def test_click_demo_no_write(self):
        self.assertEqual(self.post_click({"id":"sou261315"}),{"recorded":False})
        self.assertEqual(self.get("/api/trends")["mini_ranking"],[])

    def test_click_requires_auth_and_admin(self):
        self.server.catalog.demo=False;self.server.admin_only_id=999
        auth=signed(auth_date=str(int(time.time())))
        with patch.object(self.server.catalog,"read") as read:
            for header,status in (("",401),(auth,403)):
                with self.assertRaises(HTTPError) as exc:
                    self.post_click({"id":"sou261315"},header)
                self.assertEqual(exc.exception.code,status)
            read.assert_not_called()

    def test_click_signed_identity_no_override(self):
        items,_=self.server.catalog.read()
        self.server.catalog.demo=False;self.server.admin_only_id=42
        auth=signed(auth_date=str(int(time.time())))
        self.server.catalog.clicks.enabled=True
        with patch.object(self.server.catalog,"read",return_value=(items,set())),patch.object(self.server.catalog.clicks,"record",return_value=True) as recorded:
            self.assertEqual(self.post_click({"id":"sou261315"},auth),{"recorded":True})
            recorded.assert_called_once_with("sou261315",items,42)
            with self.assertRaises(HTTPError) as exc:
                self.post_click({"id":"sou261315","user_id":999},auth)
            self.assertEqual(exc.exception.code,400)

    def test_type_filter_demo_unconfirmed(self):
        data=self.get("/api/search?scope=catalog&kind=unknown")
        self.assertEqual((data["total"],data["unknown_total"],data["kind"]),(2,2,"unknown"))
        data=self.get("/api/search?scope=catalog&kind=channel")
        self.assertEqual((data["total"],data["unknown_total"]),(0,2))
        with self.assertRaises(HTTPError) as e:
            self.get("/api/search?kind=bogus")
        self.assertEqual(e.exception.code,400)

    def test_review_demo_never_exposes_data(self):
        self.server.review_admin_id=0
        self.assertFalse(self.get("/api/catalog")["can_review"])
        with patch("server.pending_review_view") as read:
            with self.assertRaises(HTTPError) as e:
                self.get("/api/admin/review")
            self.assertEqual(e.exception.code,403)
            read.assert_not_called()

    def test_review_requires_superadmin_even_when_public(self):
        self.server.catalog.demo=False
        self.server.admin_only_id=None
        self.server.review_admin_id=999
        auth=signed(auth_date=str(int(time.time())))
        with patch("server.pending_review_view") as read:
            for header,status in (("",401),(auth,403)):
                with self.assertRaises(HTTPError) as e:
                    self.get("/api/admin/review",header)
                self.assertEqual(e.exception.code,status)
            read.assert_not_called()

    def test_review_admin_signed_read_only_and_no_override(self):
        items,blocked=self.server.catalog.read()
        self.server.catalog.demo=False;self.server.review_admin_id=42
        auth=signed(auth_date=str(int(time.time())))
        with patch("server.pending_review_view",return_value={"items":[],"page":2,"has_more":False}) as read:
            with patch.object(self.server.catalog,"read",return_value=(items,blocked)):
                self.assertTrue(self.get("/api/catalog",auth)["can_review"])
                self.assertEqual(self.get("/api/admin/review?page=2",auth)["page"],2)
                read.assert_called_once_with(2)
                for path in ("/api/admin/review?page=0","/api/admin/review?user_id=42"):
                    with self.assertRaises(HTTPError) as e:
                        self.get(path,auth)
                    self.assertEqual(e.exception.code,400)
                self.assertEqual(read.call_count,1)

    def workflow_post(self,path,data,header=""):
        with urlopen(Request(self.base+path,data=json.dumps(data).encode(),headers={"Content-Type":"application/json","X-Telegram-Init-Data":header},method="POST"),timeout=3) as res:
            return json.loads(res.read())

    def test_workflow_demo_and_disabled_deny_writes(self):
        paths=("/api/resources/submit","/api/resources/report","/api/admin/review","/api/admin/reports/resolve")
        with patch("server.workflow.submit") as submit,patch("server.workflow.review") as review:
            for path in paths:
                with self.assertRaises(HTTPError) as exc:
                    self.workflow_post(path,{})
                self.assertEqual(exc.exception.code,403)
            self.server.catalog.demo=False;self.server.review_admin_id=42
            auth=signed(auth_date=str(int(time.time())))
            for path in paths:
                with self.assertRaises(HTTPError) as exc:
                    self.workflow_post(path,{},auth)
                self.assertEqual(exc.exception.code,403)
            submit.assert_not_called();review.assert_not_called()

    def test_signed_submit_and_mine_use_identity(self):
        self.server.catalog.demo=False;self.server.catalog.resource_writes=True
        auth=signed(auth_date=str(int(time.time())))
        data={"name":"测试","category":"工具","link":"https://t.me/example","description":"测试描述"}
        with patch("server.legacy_links_for_write",return_value=set()),patch("server.workflow.submit",return_value={"id":"71","status":"pending"}) as submit,patch("server.workflow.owner_view",return_value={"items":[],"page":2}) as mine:
            self.assertEqual(self.workflow_post("/api/resources/submit",data,auth)["id"],"71")
            submit.assert_called_once_with(data,42,telegram_link,set())
            self.get("/api/resources/mine?page=2",auth);mine.assert_called_once_with(42,2)
            with self.assertRaises(HTTPError) as exc:
                self.get("/api/resources/mine?user_id=99",auth)
            self.assertEqual(exc.exception.code,400)

    def test_admin_workflow_gates_and_no_notification_identity_leak(self):
        self.server.catalog.demo=False;self.server.catalog.resource_writes=True;self.server.review_admin_id=999
        auth=signed(auth_date=str(int(time.time())))
        with patch("server.workflow.review",return_value={"id":"71","status":"rejected","_notify_user":99,"_note":"原因"}) as review,patch("server.workflow.reports_view") as reports,patch("server.workflow.audit_view") as audit,patch("server.send_workflow_notification") as notify:
            for path in ("/api/admin/reports","/api/admin/audit"):
                with self.assertRaises(HTTPError) as exc:self.get(path,auth)
                self.assertEqual(exc.exception.code,403)
            with self.assertRaises(HTTPError) as exc:self.workflow_post("/api/admin/review",{"id":"71","decision":"rejected","note":"原因"},auth)
            self.assertEqual(exc.exception.code,403);review.assert_not_called();reports.assert_not_called();audit.assert_not_called()
            self.server.review_admin_id=42
            result=self.workflow_post("/api/admin/review",{"id":"71","decision":"rejected","note":"原因"},auth)
            self.assertEqual(result,{"id":"71","status":"rejected","notification":"disabled"});notify.assert_not_called()

    def release_auth(self,uid):
        return signed(auth_date=str(int(time.time())),user=json.dumps({"id":uid,"first_name":"测试"}))

    def beta_mode(self):
        self.server.catalog.demo=False
        self.server.admin_only_id=None
        self.server.review_admin_id=42
        self.server.beta_user_ids=frozenset({51})

    def test_beta_denies_unlisted_and_unsigned_before_database(self):
        self.beta_mode()
        with patch.object(self.server.catalog,"read") as read,patch("server.database_view") as db,patch("server.workflow.submit") as submit:
            for header,code in (("",401),(self.release_auth(99),403)):
                for path in ("/api/catalog","/api/orders","/api/resources/mine","/api/admin/readiness"):
                    with self.subTest(path=path,code=code),self.assertRaises(HTTPError) as exc:
                        self.get(path,header)
                    self.assertEqual(exc.exception.code,code)
                for path in ("/api/resources/submit","/api/click","/api/admin/review"):
                    with self.assertRaises(HTTPError) as exc:
                        self.workflow_post(path,{},header)
                    self.assertEqual(exc.exception.code,code)
            read.assert_not_called();db.assert_not_called();submit.assert_not_called()

    def test_beta_allows_admin_and_tester_but_keeps_orders_owner_scoped(self):
        self.beta_mode()
        with patch("server.database_view",return_value={"items":[]}) as db,patch("server.database_order_detail",return_value=None) as detail:
            for uid in (42,51):
                self.get("/api/orders",self.release_auth(uid))
                db.assert_called_with(uid,1)
            with self.assertRaises(HTTPError) as exc:
                self.get("/api/order?order_id=23",self.release_auth(51))
            self.assertEqual(exc.exception.code,404)
            detail.assert_called_once_with(51,23)
        health=self.get("/health")
        self.assertEqual(health["access_mode"],"beta")
        self.assertFalse(health["admin_only"])
        self.assertNotIn("beta_user_ids",health)

    def test_beta_tester_not_administrator(self):
        self.beta_mode()
        with patch("server.release_readiness") as readiness,patch("server.workflow.review") as review,patch("server.database_admin_orders") as orders:
            for path in ("/api/admin/readiness","/api/admin/overview","/api/admin/audit","/api/admin/review","/api/admin/orders","/api/admin/reports"):
                with self.assertRaises(HTTPError) as exc:
                    self.get(path,self.release_auth(51))
                self.assertEqual(exc.exception.code,403)
            self.server.catalog.resource_writes=True
            with self.assertRaises(HTTPError) as exc:
                self.workflow_post("/api/admin/review",{},self.release_auth(51))
            self.assertEqual(exc.exception.code,403)
            readiness.assert_not_called();review.assert_not_called();orders.assert_not_called()

    def test_readiness_admin_only_and_no_overrides(self):
        with patch("server.release_readiness",return_value={"version":"2.0"}) as check:
            with self.assertRaises(HTTPError) as exc:
                self.get("/api/admin/readiness")
            self.assertEqual(exc.exception.code,403)
            self.beta_mode()
            self.assertEqual(self.get("/api/admin/readiness",self.release_auth(42)),{"version":"2.0"})
            with self.assertRaises(HTTPError) as exc:
                self.get("/api/admin/readiness?user_id=99",self.release_auth(42))
            self.assertEqual(exc.exception.code,400)
            check.assert_called_once_with(self.server)

    def test_readiness_read_only_no_secret_or_provider_calls(self):
        self.beta_mode()
        self.server.catalog.resource_writes=True
        with patch("server.ops.database_overview",return_value={}) as db,patch("server.workflow.schema_preflight",return_value={"schema_ok":True,"write_privileges_ok":True,"missing":[],"denied":[]}) as preflight,patch.object(self.server.catalog.ops,"snapshot",return_value={"state":"ok"}),patch.object(self.server.catalog,"external") as external,patch.dict("os.environ",{"MINIAPP_INCLUDE_LEGACY":"0"}):
            result=release_readiness(self.server)
            self.assertEqual(result["blocking"],0)
            self.assertTrue(result["manual_required"])
            self.assertEqual(result["access_mode"],"beta")
            rows={x["key"]:x["status"] for x in result["checks"]}
            self.assertEqual(rows["https"],"manual")
            self.assertEqual(rows["database"],"ok")
            self.assertEqual(rows["resource_write"],"ok")
            self.assertNotIn(TOKEN,json.dumps(result))
            db.assert_called_once_with(7);preflight.assert_called_once();external.assert_not_called()

    def test_readiness_reports_failures_without_exception_details(self):
        self.beta_mode()
        self.server.catalog.resource_writes=True
        with patch("server.ops.database_overview",side_effect=RuntimeError("private-database-url")),patch("server.workflow.schema_preflight",return_value={"schema_ok":False,"write_privileges_ok":False}),patch.object(self.server.catalog.ops,"snapshot",return_value={"state":"unavailable"}):
            result=release_readiness(self.server)
            self.assertEqual(result["blocking"],3)
            self.assertNotIn("private-database-url",json.dumps(result))

    def test_global_api_cap_applies_before_database(self):
        self.beta_mode()
        self.server.api_global=RateLimit(1,60)
        with patch("server.database_view",return_value={"items":[]}) as db:
            self.get("/api/orders",self.release_auth(42))
            with self.assertRaises(HTTPError) as exc:
                self.get("/api/orders",self.release_auth(51))
            self.assertEqual(exc.exception.code,429)
            db.assert_called_once_with(42,1)

    def test_connection_cap_rejects_without_spawning_request(self):
        for _ in range(MAX_CONNECTIONS):
            self.assertTrue(self.server.connections.acquire(blocking=False))
        try:
            with self.assertRaises(HTTPError) as exc:
                self.get("/health")
            self.assertEqual(exc.exception.code,503)
        finally:
            for _ in range(MAX_CONNECTIONS):
                self.server.connections.release()
        self.assertEqual(self.get("/health")["status"],"ok")

    def test_suggestions_signed_and_no_external_or_telemetry(self):
        self.beta_mode()
        row=SearchV18Tests.item("Python 开发","python_one")
        with patch.object(self.server.catalog,"read",return_value=([row],set())) as read,patch.object(self.server.catalog,"external") as external,patch.object(self.server.catalog.ops,"record") as metrics,patch.object(self.server.catalog.hot,"record") as hot:
            for header,code in (("",401),(self.release_auth(99),403)):
                with self.assertRaises(HTTPError) as exc:self.get("/api/suggestions?q=python",header)
                self.assertEqual(exc.exception.code,code)
            read.assert_not_called()
            self.assertEqual(self.get("/api/suggestions?q=pyhton",self.release_auth(51))["items"][0]["id"],"python_one")
            external.assert_not_called();metrics.assert_not_called();hot.assert_not_called()

    def test_suggestion_rate_separate_and_bad_parameters(self):
        self.beta_mode()
        self.server.suggestion_rate=RateLimit(2,60)
        with patch.object(self.server.catalog,"read",return_value=([],set())) as read,patch("server.database_view",return_value={"items":[]}) as orders:
            auth=self.release_auth(51)
            with self.assertRaises(HTTPError) as exc:self.get("/api/suggestions?q=a&q=b",auth)
            self.assertEqual(exc.exception.code,400);read.assert_not_called()
            self.get("/api/suggestions?q=python",auth)
            with self.assertRaises(HTTPError) as exc:self.get("/api/suggestions?q=python",auth)
            self.assertEqual(exc.exception.code,429)
            self.get("/api/orders",auth);orders.assert_called_once_with(51,1)

    def test_zero_results_offer_catalog_typo_suggestion(self):
        self.beta_mode()
        row=SearchV18Tests.item("Python 教学","python_one")
        with patch.object(self.server.catalog,"read",return_value=([row],set())),patch.object(self.server.catalog,"external") as external:
            d=self.get("/api/search?q=pyhton&scope=catalog",self.release_auth(51))
            self.assertEqual(d["total"],0);self.assertEqual(d["suggestions"][0]["id"],"python_one")
            external.assert_not_called()

    def test_new_admin_views_denied_to_beta_and_unsigned(self):
        self.beta_mode()
        with patch("server.workflow.inventory_view") as inventory,patch.object(self.server.catalog.ops,"beta_activity") as metrics:
            for header,code in (("",401),(self.release_auth(99),403),(self.release_auth(51),403)):
                for path in ("/api/admin/inventory","/api/admin/beta"):
                    with self.assertRaises(HTTPError) as exc:self.get(path,header)
                    self.assertEqual(exc.exception.code,code)
            inventory.assert_not_called();metrics.assert_not_called()

    def test_inventory_admin_query_and_parameters(self):
        self.beta_mode();auth=self.release_auth(42)
        with patch("server.workflow.inventory_view",return_value={"items":[]}) as view:
            self.assertEqual(self.get("/api/admin/inventory?page=2&status=disabled&q=abc",auth),{"items":[]})
            view.assert_called_once_with(2,"disabled","abc",telegram_link)
            for path in ("/api/admin/inventory?page=1&page=2","/api/admin/inventory?user_id=51"):
                with self.assertRaises(HTTPError) as exc:self.get(path,auth)
                self.assertEqual(exc.exception.code,400)
            view.assert_called_once()

    def test_admin_beta_metrics_no_allowlist_ids(self):
        self.beta_mode()
        with patch.object(self.server.catalog.ops,"beta_activity",return_value={"state":"ok","opened_7d":1}) as activity:
            data=self.get("/api/admin/beta",self.release_auth(42))
            self.assertEqual(data,{"access_mode":"beta","allowed_testers":1,"max_testers":20,"activity":{"state":"ok","opened_7d":1}})
            activity.assert_called_once_with(frozenset({51}),TOKEN)
            with self.assertRaises(HTTPError) as exc:self.get("/api/admin/beta?user_id=51",self.release_auth(42))
            self.assertEqual(exc.exception.code,400)

    def test_static(self):
        with urlopen(self.base+"/",timeout=3) as response:
            self.assertIn("搜搜".encode(), response.read())
            self.assertIn("no-store",response.headers["Cache-Control"])


if __name__ == "__main__":
    unittest.main()
