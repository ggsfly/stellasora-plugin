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


if __name__ == "__main__":
    unittest.main(verbosity=2)
