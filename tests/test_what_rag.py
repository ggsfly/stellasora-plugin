# -*- coding: utf-8 -*-
"""stellasora_what 混合检索（Stage 2/3）综合离线验收与 TQ1–TQ12 黄金问句集。

运行：
    F:/MaiBot/.venv/Scripts/python.exe -X utf8 -B -m pytest plugins/ggsfly_stellasora-plugin/tests/test_what_rag.py -q
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
import asyncio
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import what_cards  # noqa: E402
import what_db  # noqa: E402
import what_embed  # noqa: E402
import what_offline  # noqa: E402
import what_parse  # noqa: E402
import what_rag  # noqa: E402

SNAPSHOT_DIR = ROOT / ".zcode" / "what-research" / "20261125-full"


class RealSnapshotRagTests(unittest.TestCase):
    """基于 20261125-full 真实 722 篇快照，覆盖 TQ1–TQ12 及关键回归反例。"""

    @classmethod
    def setUpClass(cls) -> None:
        if not (SNAPSHOT_DIR / "manifest.json").exists():
            raise unittest.SkipTest(f"真实快照不存在：{SNAPSHOT_DIR}")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls.tmp.name) / "what_v2.sqlite3"
        articles, entries, report = what_offline.parse_snapshot(SNAPSHOT_DIR)
        assert not report["blocking"], report
        cdks = [
            {"server_id": "132", "server_name": "国服", "code": "LEAFIA", "reward_text": "星之砂*100", "end_at": 1796313600, "is_permanent": False, "last_verified": "2026-11-25T21:40:00+08:00"},
            {"server_id": "132", "server_name": "国服", "code": "EXPIRED999", "reward_text": "已过期测试", "end_at": 1700000000, "is_permanent": False, "last_verified": "2026-11-25T21:40:00+08:00"},
            {"server_id": "132", "server_name": "国服", "code": "1stanniv", "reward_text": "星之砂*100", "end_at": 0, "is_permanent": True, "last_verified": "2026-11-25T21:40:00+08:00"},
            {"server_id": "133", "server_name": "国际服", "code": "GLOBALONLY", "reward_text": "星之砂*200", "end_at": 0, "is_permanent": True, "last_verified": "2026-11-25T21:40:00+08:00"},
        ]
        what_db.build_from_articles(
            cls.db_path,
            articles,
            entries=entries,
            cdks=cdks,
            meta={"schema": "what-2", "built_at": "2026-11-25T21:40:00+08:00"},
            last_checked_at="2026-11-25T21:40:00+08:00",
        )
        cls.conn = what_db.open_db(str(cls.db_path), readonly=True)
        cls.now = datetime(2026, 11, 25, 13, 0, 0, tzinfo=timezone.utc)
        cls.src_ver = {
            "wiki": "2026-11-25T21:40:00+08:00",
            "cdk": "2026-11-25T21:40:00+08:00",
            "pool": "2026-11-25T21:40:00+08:00",
        }

    @classmethod
    def tearDownClass(cls) -> None:
        cls.conn.close()
        cls.tmp.cleanup()

    def ask(self, q: str, **kwargs) -> what_rag.QueryReport:
        return what_rag.query_text(
            self.conn,
            q,
            now=kwargs.pop("now", self.now),
            source_verified=self.src_ver,
            last_verified="2026-11-25T21:40:00+08:00",
            **kwargs,
        )

    def test_tq1_sigil_effects_and_monster_weakness(self) -> None:
        # 秘纹 晴之花 展开全部主位与辅位效果及激活条件
        r = self.ask("晴之花特效是啥")
        self.assertEqual(r.status, "ok")
        self.assertIn("主位效果1", r.content)
        self.assertIn("辅位效果1", r.content)
        self.assertIn("714365.html", r.content)
        # 晴之花特效（含技能名与激活条件分隔、初始等级说明）
        self.assertIn("主位效果1《晴之花》", r.content)
        self.assertIn("绝招之音 ≥Lv.10、水之音 ≥Lv.10", r.content)

        # 优叶的专武与秘纹特效（含技能名、无「不是秘纹」矛盾警告、无英文 birthday）
        r_pair = self.ask("优叶的专武和秘纹特效是什么")
        self.assertEqual(r_pair.status, "ok")
        self.assertIn("《帐幕下的酣梦》", r_pair.content)
        self.assertIn("主位效果2《觅迹之击》", r_pair.content)
        self.assertIn("技巧之音 ≥Lv.10、地之音 ≥Lv.10", r_pair.content)
        self.assertNotIn("不是秘纹", r_pair.content)

        r_sig = self.ask("优叶的秘纹特效是什么")
        self.assertEqual(r_sig.status, "ok")
        self.assertIn("《帐幕下的酣梦》", r_sig.content)
        self.assertNotIn("不是秘纹", r_sig.content)

        # 优叶一命与生日字段中文化 + 东八区截至时间
        for tq in ("优叶一命什么效果", "优叶命座效果", "优叶星魂效果", "优叶天赋效果"):
            r_tal = self.ask(tq)
            self.assertEqual(r_tal.status, "ok", tq)
            self.assertIn("第1天赋", r_tal.content, tq)
            self.assertNotIn("不是秘纹", r_tal.content, tq)

        # 未命中的结构化查询（越界命座 / 非秘纹实体问主位效果）：直接 not_found，不穿透 RAG
        r_t99 = self.ask("优叶第99命效果")
        self.assertEqual(r_t99.status, "not_found")
        self.assertIn("没有第99天赋", r_t99.content)
        self.assertIn("检索模式：structured", r_t99.content)
        self.assertNotIn("[E1]", r_t99.content)

        r_main = self.ask("优叶主位效果")
        self.assertEqual(r_main.status, "not_found")
        self.assertIn("没有秘纹主位效果", r_main.content)
        self.assertIn("检索模式：structured", r_main.content)
        self.assertNotIn("[E1]", r_main.content)

        r_bday = self.ask("优叶的生日是什么时候")
        self.assertEqual(r_bday.status, "ok")
        self.assertIn("优叶 生日：3月5日", r_bday.content)
        self.assertNotIn("birthday", r_bday.content)
        self.assertIn("检索模式：structured", r_bday.content)

        # 男魔王与不存在角色 CV：明确返回 not_found，不漏出整表 魔王(女) 与 OP/ED
        for cvq in ("男魔王的CV是谁", "完全不存在的角色小鼠鼠的CV是谁"):
            r_mcv = self.ask(cvq)
            self.assertEqual(r_mcv.status, "not_found", cvq)
            self.assertIn("727328.html", r_mcv.content, cvq)
            self.assertNotIn("飯田ヒカル", r_mcv.content, cvq)

        # 怪物 翠煌之刃 弱点栏为纯图，如实告知原页只有图示，不编造属性名
        rm = self.ask("翠煌之刃弱点是什么")
        self.assertEqual(rm.status, "not_found")
        self.assertIn("原页只有图示", rm.content)
        self.assertIn("711586.html", rm.content)

    def test_tq2_maowang_theater_collection_and_bilibili_video(self) -> None:
        r = self.ask("魔王酱小剧场在哪看")
        self.assertEqual(r.status, "ok")
        self.assertIn("704646.html", r.content)
        self.assertIn("https://www.bilibili.com/video/BV1wDRjBREib", r.content)

    def test_tq3_maowang_emoji_links_no_image_attachment(self) -> None:
        r = self.ask("我想看看魔王酱的可爱表情包")
        self.assertEqual(r.status, "ok")
        self.assertIn("719780.html", r.content)
        self.assertIn("https://www.bilibili.com/opus/", r.content)
        self.assertIn("魔魔王", r.content)

    def test_tq4_official_comics_lists_two_main_sections(self) -> None:
        r = self.ask("哪能看星塔旅人漫画")
        self.assertEqual(r.status, "ok")
        self.assertIn("星塔巡游", r.content)
        self.assertIn("诺瓦涂鸦", r.content)
        self.assertIn("加载漫画", r.content)

    def test_tq5_cdks_default_cn_and_filter_expired(self) -> None:
        r = self.ask("星塔旅人有啥兑换码")
        self.assertEqual(r.status, "ok")
        self.assertIn("LEAFIA", r.content)
        self.assertIn("1stanniv", r.content)
        self.assertNotIn("EXPIRED999", r.content)
        self.assertNotIn("GLOBALONLY", r.content)
        self.assertIn("redemptionCode/132", r.content)

        rg = self.ask("国际服兑换码有哪些")
        self.assertIn("GLOBALONLY", rg.content)
        self.assertIn("redemptionCode/133", rg.content)

    def test_tq6_and_tq7_chisha_and_elena_sigil_pair_public(self) -> None:
        r6 = self.ask("尘沙的专武是什么")
        self.assertEqual(r6.status, "ok")
        self.assertIn("指引前路的启明星", r6.content)
        self.assertIn("712509.html", r6.content)

        r7 = self.ask("艾琳娜的专武是什么")
        self.assertEqual(r7.status, "ok")
        self.assertIn("指引前路的启明星", r7.content)
        self.assertIn("728992.html", r7.content)
        # 无剧透隔离：尘沙(源初) 与 艾琳娜 同卡合并且不因重复抓取产生重复天赋
        talents = self.conn.execute(
            "SELECT COUNT(*) FROM fact WHERE entity_id=(SELECT entity_id FROM entity WHERE content_id=728992) AND field_key='skill.talent'"
        ).fetchone()[0]
        self.assertEqual(talents, 5)

    def test_tq8_non_request_exclamation_returns_no_request(self) -> None:
        r = self.ask("翠煌之刃太难打了吧~")
        self.assertEqual(r.status, "no_request")

    def test_tq9_and_tq10_current_and_future_pools(self) -> None:
        r9 = self.ask("现在是什么卡池")
        self.assertEqual(r9.status, "ok")
        self.assertIn("风影", r9.content)
        self.assertIn("优叶", r9.content)
        self.assertIn("712509.html", r9.content)

        r10 = self.ask("下个卡池是谁")
        self.assertEqual(r10.status, "not_available")
        self.assertIn("未收录", r10.content)
        self.assertNotIn("风影", r10.content)
        self.assertNotIn("优叶", r10.content)

    def test_tq11_cat_eye_cv_from_table_727328(self) -> None:
        r = self.ask("猫眼声优是谁")
        self.assertEqual(r.status, "ok")
        self.assertIn("瑞比", r.content)
        self.assertIn("佐倉綾音", r.content)
        self.assertIn("727328.html", r.content)

    def test_tq12_chisha_fifth_talent_slot_exact(self) -> None:
        r = self.ask("尘沙五命什么效果")
        self.assertEqual(r.status, "ok")
        self.assertIn("未解的断章", r.content)
        self.assertIn("与你相逢在黎明", r.content)
        self.assertIn("第5天赋", r.content)

    def test_typo_pinyin_clarify_and_leaderboard_and_zero_word_guide(self) -> None:
        # 音近错别字：不瞎猜数值，明确返回候选澄清
        r_typo = self.ask("有夜90级攻击")
        self.assertEqual(r_typo.status, "clarify")
        self.assertIn("优叶", r_typo.content)
        self.assertNotIn("7484", r_typo.content)

        # 口头查榜引导指令
        r_lb = self.ask("联合讨伐多少分")
        self.assertEqual(r_lb.status, "ok")
        self.assertIn("/st_bb", r_lb.content)

        # 705622 word_count=0 的长攻略可被新手问题召回
        r_newbie = self.ask("新手怎么玩开荒攻略")
        self.assertEqual(r_newbie.status, "ok")
        self.assertIn("705622.html", r_newbie.content)

        # 默认魔王酱立绘指 715262
        r_art = self.ask("魔王立绘")
        self.assertEqual(r_art.status, "ok")
        self.assertIn("715262.html", r_art.content)
        self.assertIn("391", r_art.content)

        # 心钥平时隔离（含直接查 726575.html URL 而不含“心钥”二字），明确点名「心钥」时才开放
        r_hk_off = self.ask("新手推荐礼物")
        self.assertNotIn("726575.html", r_hk_off.content)
        r_hk_url = self.ask("https://www.gamekee.com/stellasora/726575.html")
        self.assertEqual(r_hk_url.status, "not_found")
        self.assertNotIn("心钥文本", r_hk_url.content)
        r_hk_on = self.ask("心钥文本有哪些")
        self.assertIn("726575.html", r_hk_on.content)

        # 裸问“队伍码”与“下次卡池是谁”均在硬护栏层拦截，不回落当前卡池、也不清空拒发提示
        r_tc = self.ask("队伍码")
        self.assertEqual(r_tc.status, "not_available")
        self.assertIn("stellasora_how", r_tc.content)
        r_next_pool = self.ask("下次卡池是谁")
        self.assertEqual(r_next_pool.status, "not_available")
        self.assertNotIn("风影", r_next_pool.content)
        self.assertNotIn("优叶", r_next_pool.content)

        # 反例：目前下期卡池是谁 / 风影几时会复刻 / 现在查得到上期卡池是谁吗 等各类口语前缀时态互斥
        for fq in (
            "现在知道下期卡池是谁吗",
            "目前知道下期卡池是谁吗",
            "目前下期卡池是谁",
            "风影什么时候复刻",
            "风影啥时候能复刻",
            "风影几时会复刻",
        ):
            rf = self.ask(fq)
            self.assertEqual(rf.status, "not_available", fq)
            self.assertNotIn("帐幕下的酣梦", rf.content, fq)
            self.assertNotIn("国服当前卡池", rf.content, fq)
        for pq in ("上期卡池是谁", "现在能告诉我上期卡池是谁吗", "现在查得到上期卡池是谁吗"):
            rp = self.ask(pq)
            self.assertEqual(rp.status, "ok", pq)
            self.assertIn("历史卡池", rp.content, pq)
            self.assertNotIn("风影", rp.content, pq)
            self.assertNotIn("优叶", rp.content, pq)

        # URL 清洗反例：放行普通多段英文长路径，拦截 query/path 内含真实 36 位码（含裸 + 与 %2B/%2F 编码）
        self.assertFalse(what_rag._url_contains_team_code("https://www.example.com/abcdefghijklmnopqrstuvwx/1234567891234567890"))
        self.assertTrue(what_rag._url_contains_team_code("https://example.com/path?code=" + "A" * 34 + "%2B%2F"))
        self.assertTrue(what_rag._url_contains_team_code("https://example.com/path?code=" + "A" * 34 + "+/"))


class PoolDateAndBiliParserTests(unittest.TestCase):
    def test_pool_date_validation(self) -> None:
        self.assertEqual(what_parse.parse_pool_period("26.11.17-26.12.01"), ("2026-11-17", "2026-12-01"))
        self.assertEqual(what_parse.parse_pool_period("25.12.30-26.1.20"), ("2025-12-30", "2026-01-20"))
        self.assertEqual(what_parse.parse_pool_period("12.30-1.20", default_year=2025), ("2025-12-30", "2026-01-20"))
        self.assertEqual(what_parse.parse_pool_period("26.02.30-26.03.05"), (None, None))
        self.assertEqual(what_parse.parse_pool_period("26.12.01-26.11.17"), (None, None))

    def test_bilibili_iframe_whitelist(self) -> None:
        self.assertEqual(
            what_parse.normalize_bilibili_embed_url("//player.bilibili.com/player.html?bvid=BV1wDRjBREib&p=1"),
            "https://www.bilibili.com/video/BV1wDRjBREib",
        )
        self.assertEqual(
            what_parse.normalize_bilibili_embed_url("https://player.bilibili.com/player.html?bvid=BV1wDRjBREib&p=2"),
            "https://www.bilibili.com/video/BV1wDRjBREib?p=2",
        )
        self.assertIsNone(what_parse.normalize_bilibili_embed_url("https://evil.example/player.html?bvid=BV1wDRjBREib"))
        self.assertIsNone(what_parse.normalize_bilibili_embed_url("javascript:alert(1)"))


class EmbedAndFaissTests(unittest.TestCase):
    """Stage 3：5 元指纹缓存、同维异模型拒收、零向量拒收与 hybrid→lexical_only 显式降级。"""

    def _run(self, coro):
        return asyncio.run(coro)

    def test_build_reuse_model_drift_and_zero_norm_guards(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        try:
            root = Path(tmp.name) / "what"
            staging = root / "staging"
            items = [
                (1, what_cards.chunk_hash_of("文本A"), "文本A"),
                (2, what_cards.chunk_hash_of("文本B"), "文本B"),
            ]

            def fake_vec(idx: int, val: float = 1.0):
                v = [0.0] * 4
                v[idx % 4] = val
                return v

            async def embed_m1(*, text=None, texts=None, task_name="embedding"):
                if text is not None:
                    return {"success": True, "embedding": fake_vec(0, 3.0), "model_name": "qwen3.7-text-embedding-flash"}
                return {
                    "success": True,
                    "results": [
                        {"embedding": fake_vec(i + 1, 2.0), "model_name": "qwen3.7-text-embedding-flash"}
                        for i, _ in enumerate(texts)
                    ],
                }

            # 1) 首次构建 hybrid 成功（非零且已归一化）
            out1 = self._run(
                what_embed.build_faiss_for_staging(
                    root=root, staging_dir=staging, rag_items=items, embed_fn=embed_m1
                )
            )
            self.assertEqual(out1.mode, "hybrid")
            self.assertIsNone(out1.degraded_reason)
            self.assertIsNotNone(out1.faiss_staging_path)
            self.assertTrue(out1.faiss_staging_path.is_file())
            self.assertEqual((out1.reused, out1.computed), (0, 2))

            # 2) 第二次同模型同 hash 零成本复用
            called = {"batch": 0}

            async def embed_m1_reuse(*, text=None, texts=None, task_name="embedding"):
                if text is not None:
                    return {"success": True, "embedding": fake_vec(0, 3.0), "model_name": "qwen3.7-text-embedding-flash"}
                called["batch"] += 1
                return {"success": True, "results": []}

            out2 = self._run(
                what_embed.build_faiss_for_staging(
                    root=root, staging_dir=staging, rag_items=items, embed_fn=embed_m1_reuse
                )
            )
            self.assertEqual(out2.mode, "hybrid")
            self.assertEqual((out2.reused, out2.computed, called["batch"]), (2, 0, 0))

            # 3) 查询侧「同维异模型」防线：4 维但模型名变成 other-emb-4d → 拒绝返回 hybrid，显式降级 lexical_only
            async def embed_other_model(*, text=None, texts=None, task_name="embedding"):
                return {"success": True, "embedding": fake_vec(1, 5.0), "model_name": "other-emb-4d"}

            hits, qmode, qreason = self._run(
                what_embed.search_faiss_for_query(
                    query="找文本B",
                    faiss_path=out1.faiss_staging_path,
                    fingerprint_raw=out1.fingerprint.as_dict(),
                    embed_fn=embed_other_model,
                )
            )
            self.assertEqual(hits, [])
            self.assertEqual(qmode, "lexical_only")
            self.assertIn("query_model_mismatch", qreason or "")

            # 4) 同模型查询正常召回 chunk_id=2（传入查询轴 1 的向量）
            async def embed_m1_q2(*, text=None, texts=None, task_name="embedding"):
                return {"success": True, "embedding": fake_vec(1, 3.0), "model_name": "qwen3.7-text-embedding-flash"}

            hits_ok, ok_mode, ok_reason = self._run(
                what_embed.search_faiss_for_query(
                    query="找文本B",
                    faiss_path=out1.faiss_staging_path,
                    fingerprint_raw=out1.fingerprint.as_dict(),
                    embed_fn=embed_m1_q2,
                )
            )
            self.assertEqual(ok_mode, "hybrid")
            self.assertIsNone(ok_reason)
            self.assertEqual(hits_ok[0][0], 2)

            # 5) 零向量拒收：构建与查询均拒收全 0 向量并显式降级
            async def embed_zero(*, text=None, texts=None, task_name="embedding"):
                if text is not None:
                    return {"success": True, "embedding": [0.0, 0.0, 0.0, 0.0], "model_name": "qwen3.7-text-embedding-flash"}
                return {"success": True, "results": [{"embedding": [0.0, 0.0, 0.0, 0.0], "model_name": "qwen3.7-text-embedding-flash"}]}

            out_zero = self._run(
                what_embed.build_faiss_for_staging(
                    root=root, staging_dir=staging, rag_items=items, embed_fn=embed_zero
                )
            )
            self.assertEqual(out_zero.mode, "lexical_only")
            self.assertIn("zero_or_nonfinite_norm", out_zero.degraded_reason or "")

            # 6) batch 项缺少 model_name 时拒收，绝不挂探针模型名伪装写缓存
            async def embed_batch_missing_model(*, text=None, texts=None, task_name="embedding"):
                if text is not None:
                    return {"success": True, "embedding": fake_vec(0, 1.0), "model_name": "qwen3.7-text-embedding-flash"}
                return {"success": True, "results": [{"embedding": fake_vec(1, 1.0)}]}

            out_nomodel = self._run(
                what_embed.build_faiss_for_staging(
                    root=root,
                    staging_dir=staging,
                    rag_items=[
                        (10, what_cards.chunk_hash_of("新文本0"), "新文本0"),
                        (11, what_cards.chunk_hash_of("新文本1"), "新文本1"),
                    ],
                    embed_fn=embed_batch_missing_model,
                )
            )
            self.assertEqual(out_nomodel.mode, "lexical_only")
            self.assertIn("batch_missing_model_name", out_nomodel.degraded_reason or "")

            # 8) 完全无关查询 + 负相似度向量命中不得返回 ok（what_rag 必须拒收负/低相似度，回归 not_found）
            mem_db = sqlite3.connect(":memory:")
            mem_db.row_factory = sqlite3.Row
            what_db.create_schema(mem_db)
            mem_db.execute(
                "INSERT INTO rag_doc(doc_id,doc_key,doc_kind,title,source_url) VALUES(1,'k1','sigil_card','无关秘纹','https://www.gamekee.com/stellasora/1.html')"
            )
            mem_db.execute(
                "INSERT INTO rag_chunk(chunk_id,doc_id,content_id,source_paths_json,heading_path,body,seg_tokens,chunk_hash,embed_text) "
                "VALUES(1,1,1,'[\"/\"]','秘纹效果','这是一条测试秘纹说明','测试 秘纹 说明','h1','测试')"
            )
            r_unrel = what_rag.query_text(
                mem_db,
                "美国联邦储备利率是多少",
                dense_candidates=[(1, -0.91)],
                search_mode="hybrid",
            )
            self.assertEqual(r_unrel.status, "not_found")
            mem_db.close()

            # 7) 查询返回非法向量元素（如 ["bad", 0] 或溢出 [10**1000]）均不外抛，安全降级 lexical_only
            for bad_vec in (["bad", 0.0, 0.0, 0.0], [10**1000, 0.0, 0.0, 0.0]):
                async def embed_bad_types(*, text=None, texts=None, task_name="embedding", _bv=bad_vec):
                    return {"success": True, "embedding": _bv, "model_name": "qwen3.7-text-embedding-flash"}

                hits_bad, bmode, breason = self._run(
                    what_embed.search_faiss_for_query(
                        query="异常类型向量",
                        faiss_path=out1.faiss_staging_path,
                        fingerprint_raw=out1.fingerprint.as_dict(),
                        embed_fn=embed_bad_types,
                    )
                )
                self.assertEqual(hits_bad, [])
                self.assertEqual(bmode, "lexical_only")
                self.assertIn("query_embed_invalid", breason or "")
        finally:
            tmp.cleanup()


class FuzzyCandidateStabilityTests(unittest.TestCase):
    """模糊候选只取决于「实体 + 别名集合」：交换别名插入顺序不得改变得分与排名。"""

    @staticmethod
    def _build_pool(rows):
        """rows: [(alias_norm, [(entity_id, name), ...]), ...] → 候选池（拼音按真实算法算）。"""
        from pypinyin import lazy_pinyin

        return tuple(
            (alias, "".join(lazy_pinyin(alias)), tuple(
                {"entity_id": eid, "kind": "traveler", "canonical_name": name,
                 "content_id": eid, "entry_id": None, "origin": "canonical", "scope": "global"}
                for eid, name in items
            ))
            for alias, items in rows
        )

    def test_same_entity_multiple_aliases_rank_is_order_independent(self):
        # 实体 1 同时挂高分别名「优叶色香」(95.0) 与低分别名「优夜香」(86.4)，
        # 实体 2 只有中分别名「优夜叶香」(87.1)。
        # 旧实现按「先遇到的别名」记分：低分先声明时实体 1 退到实体 2 之后；
        # 正确实现按实体聚合最高分，顺序无关。
        high = ("优叶色香", [(1, "优叶")])
        low = ("优夜香", [(1, "优叶")])
        other = ("优夜叶香", [(2, "优夜")])

        forward = what_rag._fuzzy_pinyin_candidates(
            "优夜色香", self._build_pool([high, low, other])
        )
        backward = what_rag._fuzzy_pinyin_candidates(
            "优夜色香", self._build_pool([low, high, other])
        )
        forward_ids = [c["entity_id"] for c in forward]
        backward_ids = [c["entity_id"] for c in backward]
        self.assertEqual(forward_ids, backward_ids)
        # 高分别名让实体 1 稳居第一（旧实现在 low 先声明时会退到第二）
        self.assertEqual(forward_ids[0], 1)

        # 实体只出现一次（聚合最高分，不因多别名重复占位）
        self.assertEqual(len(set(forward_ids)), len(forward_ids))
        self.assertEqual(sorted(forward_ids), [1, 2])

    def test_same_entity_score_takes_max_over_its_aliases(self):
        # 实体 1 的最高分来自「优叶色香」；若实现只取先遇到的那条，
        # 低分别名「优夜香」会让它掉到实体 2（「优夜叶香」）之后。
        orders = [
            [("优叶色香", [(1, "优叶")]), ("优夜香", [(1, "优叶")]), ("优夜叶香", [(2, "优夜")])],
            [("优夜香", [(1, "优叶")]), ("优叶色香", [(1, "优叶")]), ("优夜叶香", [(2, "优夜")])],
        ]
        for order in orders:
            pool = self._build_pool(order)
            cands = what_rag._fuzzy_pinyin_candidates("优夜色香", pool)
            self.assertEqual(cands[0]["entity_id"], 1, order)

    def test_query_text_fuzzy_path_is_stable(self):
        """端到端：真实库上同一错别字查询，别名插入顺序不同的两代结果一致。"""
        tmp = tempfile.TemporaryDirectory()
        try:
            def build(order):
                db_path = Path(tmp.name) / f"fuzzy-{''.join(str(x) for x in order)}.sqlite3"
                conn = sqlite3.connect(str(db_path))
                conn.row_factory = sqlite3.Row
                what_db.create_schema(conn)
                rows = [
                    (1, "traveler:1", "traveler", "优叶", 701001),
                    (2, "traveler:2", "traveler", "优夜", 701002),
                ]
                for eid, key, kind, name, cid in rows:
                    conn.execute(
                        "INSERT INTO entity(entity_id,source_key,kind,canonical_name,content_id,entry_id,source_path)"
                        " VALUES(?,?,?,?,?,NULL,'/')",
                        (eid, key, kind, name, cid),
                    )
                # 实体 1 有高分别名「优叶色香」与低分别名「优夜香」；实体 2 只有「优夜叶香」。
                # 旧实现按声明顺序记分，交换 0/1 会让澄清候选顺序翻转。
                aliases = [("优叶色香", 1), ("优夜香", 1), ("优夜叶香", 2)]
                for idx in order:
                    name, eid = aliases[idx]
                    conn.execute(
                        "INSERT INTO alias(alias_norm,alias_raw,entity_id,origin,scope)"
                        " VALUES(?,?,?,'canonical','global')",
                        (name, name, eid),
                    )
                conn.execute("INSERT INTO jieba_vocab(term,freq) VALUES('优叶',5000)")
                conn.commit()
                conn.close()
                return what_db.open_db(str(db_path), readonly=True)

            what_rag.clear_runtime_caches()
            reports = []
            for order in ([0, 1, 2], [1, 0, 2]):
                conn = build(order)
                try:
                    reports.append(what_rag.query_text(conn, "优夜色香90级攻击", search_mode="lexical_only"))
                finally:
                    conn.close()
            # 错别字查询 → 澄清候选，且两代顺序/内容完全一致
            self.assertEqual(reports[0].status, "clarify", reports[0].content)
            self.assertEqual(reports[0].status, reports[1].status)
            self.assertEqual(reports[0].content, reports[1].content)
            # 高分别名所在的实体 1 必须排在实体 2 之前（旧实现在 low 先声明时会翻转）
            self.assertIn("优叶", reports[0].content)
            self.assertLess(reports[0].content.index("优叶"), reports[0].content.index("优夜"))
        finally:
            what_rag.clear_runtime_caches()
            tmp.cleanup()


class VectorDepsOptionalTests(unittest.TestCase):
    """NumPy / FAISS 为可选依赖：缺失时必须降级 lexical_only，绝不抛 ModuleNotFoundError。"""

    @staticmethod
    def _run(coro):
        return asyncio.run(coro)

    @staticmethod
    def _items():
        return [
            (1, what_cards.chunk_hash_of("文本A"), "文本A"),
            (2, what_cards.chunk_hash_of("文本B"), "文本B"),
        ]

    async def _embed(self, *, text=None, texts=None, task_name="embedding"):
        vec = [0.0] * 4
        vec[1] = 1.0
        if text is not None:
            return {"success": True, "embedding": vec, "model_name": "m1"}
        return {"success": True, "results": [{"embedding": vec, "model_name": "m1"} for _ in texts]}

    def test_build_and_search_degrade_when_numpy_missing(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            root = Path(tmp.name) / "what"
            staging = root / "staging"

            # 先在依赖齐全时建好索引与指纹，供查询侧复用
            good = self._run(
                what_embed.build_faiss_for_staging(
                    root=root, staging_dir=staging, rag_items=self._items(), embed_fn=self._embed
                )
            )
            self.assertEqual(good.mode, "hybrid", good.degraded_reason)
            faiss_path = good.faiss_staging_path
            fingerprint = good.fingerprint.as_dict()

            # 屏蔽 NumPy 后重新探测：sys.modules["numpy"] = None 让 import 立即失败
            with mock.patch.dict(sys.modules, {"numpy": None}):
                out = self._run(
                    what_embed.build_faiss_for_staging(
                        root=root, staging_dir=staging, rag_items=self._items(), embed_fn=self._embed
                    )
                )
                self.assertEqual(out.mode, "lexical_only")
                self.assertEqual(out.degraded_reason, "numpy_unavailable")
                self.assertIsNone(out.faiss_staging_path)

                hits, mode, reason = self._run(
                    what_embed.search_faiss_for_query(
                        query="找文本B",
                        faiss_path=faiss_path,
                        fingerprint_raw=fingerprint,
                        embed_fn=self._embed,
                    )
                )
                self.assertEqual(hits, [])
                self.assertEqual(mode, "lexical_only")
                self.assertEqual(reason, "numpy_unavailable")
        finally:
            tmp.cleanup()

    def test_probe_reports_each_missing_dependency(self):
        with mock.patch.dict(sys.modules, {"numpy": None}):
            np_mod, faiss_mod, reason = what_embed._probe_vector_deps()
            self.assertIsNone(np_mod)
            self.assertIsNone(faiss_mod)
            self.assertEqual(reason, "numpy_unavailable")

        with mock.patch.dict(sys.modules, {"faiss": None}):
            np_mod, faiss_mod, reason = what_embed._probe_vector_deps()
            self.assertIsNotNone(np_mod)
            self.assertIsNone(faiss_mod)
            self.assertEqual(reason, "faiss_unavailable")

        np_mod, faiss_mod, reason = what_embed._probe_vector_deps()
        self.assertIsNone(reason)
        self.assertIsNotNone(np_mod)
        self.assertIsNotNone(faiss_mod)


class StructuredFormattingAndGuardTests(unittest.TestCase):
    """不依赖外部快照：验证时区格式化、中文字段标签、秘纹分隔、防误报与缺失 CV 拦截。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "rag_unit.sqlite3"
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            what_db.create_schema(conn)
            conn.executemany(
                "INSERT INTO article(content_id,title,title_alt,availability,source_url,doc_role,entity_kind,entity_name,entity_name_src,raw_sha256) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                [
                    (715315, "优叶", None, "ok", "https://www.gamekee.com/stellasora/715315.html", "entity_doc", "traveler", "优叶", "title", "h1"),
                    (729250, "帐幕下的酣梦", None, "ok", "https://www.gamekee.com/stellasora/729250.html", "entity_doc", "sigil", "帐幕下的酣梦", "title", "h2"),
                    (715266, "魔王(男)", None, "ok", "https://www.gamekee.com/stellasora/715266.html", "entity_doc", "npc", "魔王(男)", "title", "h3"),
                    (727328, "各角色配音人员表", None, "ok", "https://www.gamekee.com/stellasora/727328.html", "table_doc", "article", "各角色配音人员表", "title", "h4"),
                ],
            )
            conn.executemany(
                "INSERT INTO entity(entity_id,source_key,kind,canonical_name,content_id,entry_id,source_path) "
                "VALUES(?,?,?,?,?,?,?)",
                [
                    (1, "traveler:715315", "traveler", "优叶", 715315, None, "/"),
                    (2, "sigil:729250", "sigil", "帐幕下的酣梦", 729250, None, "/"),
                    (3, "npc:715266", "npc", "魔王(男)", 715266, None, "/"),
                ],
            )
            conn.executemany(
                "INSERT INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES(?,?,?,?,?)",
                [
                    ("优叶", "优叶", 1, "canonical", "global"),
                    ("帐幕下的酣梦", "帐幕下的酣梦", 2, "canonical", "global"),
                    ("男魔王", "男魔王", 3, "role_default", "role_default"),
                    ("魔王(男)", "魔王(男)", 3, "canonical", "role_default"),
                ],
            )
            conn.executemany(
                "INSERT INTO fact(entity_id,content_id,field_key,qualifier,ordinal,source_path,value_text,extra_json) "
                "VALUES(?,?,?,?,?,?,?,?)",
                [
                    (1, 715315, "birthday", "", 1, "/0", "3月5日", '{"label":"生日"}'),
                    (1, 715315, "affiliation", "", 1, "/0", "地理协会", '{"label":"所属"}'),
                    (1, 715315, "skill.talent", "", 1, "/1", "任意角色触发地系印记后增伤5%。", '{"name":"天才测绘师"}'),
                    (2, 729250, "sigil.main_effect", "", 1, "/3/0", "印记伤害提升30%。", '{"name":"帐幕下的酣梦"}'),
                    (2, 729250, "sigil.main_effect", "", 2, "/3/1", "地系伤害提升4%。激活条件：技巧之音 ≥Lv.10地之音 ≥Lv.10", '{"name":"觅迹之击"}'),
                    (2, 729250, "sigil.sub_effect", "", 1, "/4/0", "获得幸运之音2个。", '{"name":"幸运之音"}'),
                ],
            )
            conn.execute(
                "INSERT INTO pool_pair(character_name,character_cid,sigil_name,sigil_cid,raw_period,start_date,end_date,is_rerun,source_cid,source_path) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("优叶", 715315, "帐幕下的酣梦", 729250, "26.11.13-26.12.04", "2026-11-13", "2026-12-04", 0, 712509, "/0"),
            )
            conn.execute(
                "INSERT INTO chunk(chunk_id,content_id,source_path,scope,heading,block_kind,body,seg) VALUES(1,729250,'/3/0','body','主位效果','skill-more-info','Lv1 30%','lv1 30')"
            )
            conn.execute("INSERT INTO jieba_vocab(term,freq) VALUES('优叶',5000)")
            conn.execute(
                "INSERT INTO rag_doc(doc_id,doc_key,doc_kind,entity_id,content_id,title,aliases_text,tree_path,summary,source_url) "
                "VALUES(1,'art:727328','table_doc',NULL,727328,'各角色配音人员表','','','魔王（女）日配：飯田ヒカル','https://www.gamekee.com/stellasora/727328.html')"
            )
            conn.execute(
                "INSERT INTO rag_chunk(chunk_id,doc_id,content_id,source_paths_json,heading_path,body,seg_tokens,chunk_hash,embed_text) "
                "VALUES(1,1,727328,'[\"/\"]','各角色配音人员表','魔王（女） 日配：飯田ヒカル','魔王 日配 飯田ヒカル','hcv','魔王')"
            )
            conn.execute(
                "INSERT INTO rag_fts(chunk_id,title_seg,aliases_seg,tree_seg,summary_seg,body_seg) "
                "VALUES(1,'配音','','','','魔王 日配 飯田ヒカル')"
            )
            conn.commit()
        finally:
            conn.close()
        what_rag.clear_runtime_caches()
        self.conn = what_db.open_db(str(self.db_path), readonly=True)

    def tearDown(self) -> None:
        self.conn.close()
        what_rag.clear_runtime_caches()
        self.tmp.cleanup()

    def test_profile_labels_utc_conversion_and_single_url_dedup(self) -> None:
        src = {"wiki": "2026-11-28T23:39:00.233762+00:00"}
        r = what_rag.query_text(self.conn, "优叶的生日是什么时候", source_verified=src)
        self.assertEqual(r.status, "ok")
        self.assertIn("检索模式：structured", r.content)
        self.assertIn("资料截至：2026-11-29 07:39", r.content)
        self.assertIn("- 优叶 生日：3月5日", r.content)
        self.assertNotIn("birthday", r.content)
        self.assertEqual(r.content.count("https://www.gamekee.com/stellasora/715315.html"), 1)

        r_aff = what_rag.query_text(self.conn, "优叶所属哪里", source_verified=src)
        self.assertIn("- 优叶 所属：地理协会", r_aff.content)
        self.assertNotIn("affiliation", r_aff.content)

    def test_sigil_pair_with_and_without_zhuanwu_no_false_warning(self) -> None:
        for q in ("优叶的专武和秘纹特效是什么", "优叶的秘纹特效是什么"):
            r, need_vec = what_rag.needs_semantic_search(self.conn, q)
            self.assertFalse(need_vec, q)
            assert r is not None
            self.assertEqual(r.status, "ok", q)
            self.assertIn("主位效果1《帐幕下的酣梦》", r.content, q)
            self.assertIn("主位效果2《觅迹之击》", r.content, q)
            self.assertIn("激活条件：技巧之音 ≥Lv.10、地之音 ≥Lv.10", r.content, q)
            self.assertIn("辅位效果1《幸运之音》", r.content, q)
            self.assertIn("默认初始等级数值", r.content, q)
            self.assertNotIn("不是秘纹", r.content, q)
            self.assertNotIn("traveler", r.content, q)

        for tq in ("优叶一命什么效果", "优叶命座效果", "优叶星魂效果", "优叶天赋效果"):
            r_pre, need_vec = what_rag.needs_semantic_search(self.conn, tq)
            self.assertFalse(need_vec, tq)
            assert r_pre is not None
            self.assertEqual(r_pre.status, "ok", tq)
            self.assertIn("第1天赋「天才测绘师」", r_pre.content, tq)
            self.assertNotIn("不是秘纹", r_pre.content, tq)

        r_99, nv99 = what_rag.needs_semantic_search(self.conn, "优叶第99命效果")
        self.assertFalse(nv99)
        assert r_99 is not None
        self.assertEqual(r_99.status, "not_found")
        self.assertIn("没有第99天赋", r_99.content)
        self.assertIn("检索模式：structured", r_99.content)

        r_main, nv_main = what_rag.needs_semantic_search(self.conn, "优叶主位效果")
        self.assertFalse(nv_main)
        assert r_main is not None
        self.assertEqual(r_main.status, "not_found")
        self.assertIn("没有秘纹主位效果", r_main.content)
        self.assertIn("检索模式：structured", r_main.content)

        # 即便外部直接传 search_mode="structured" 进入 Step 10 RAG，也不得输出 检索模式：structured
        r_rag = what_rag.query_text(self.conn, "星塔旅人测试闲聊未知词", search_mode="structured")
        self.assertNotIn("检索模式：structured", r_rag.content)

    def test_missing_cv_does_not_leak_other_character_table(self) -> None:
        r = what_rag.query_text(self.conn, "男魔王的CV是谁")
        self.assertEqual(r.status, "not_found")
        self.assertIn("暂未收录 魔王(男) 的配音", r.content)
        self.assertNotIn("飯田ヒカル", r.content)

        r_pre, need_vec = what_rag.needs_semantic_search(self.conn, "完全不存在的角色小鼠鼠的CV是谁")
        self.assertFalse(need_vec)
        assert r_pre is not None
        self.assertEqual(r_pre.status, "not_found")
        self.assertIn("未查到该角色的配音", r_pre.content)
        self.assertIn("727328.html", r_pre.content)
        self.assertNotIn("飯田ヒカル", r_pre.content)

        r_tbl, tbl_vec = what_rag.needs_semantic_search(self.conn, "星塔旅人配音表在哪看")
        self.assertFalse(tbl_vec)
        assert r_tbl is not None
        self.assertEqual(r_tbl.status, "ok")
        self.assertIn("727328.html", r_tbl.content)


if __name__ == "__main__":
    unittest.main(verbosity=2)
