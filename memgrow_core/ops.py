# -*- coding: utf-8 -*-
"""LLM 调用 / 注入分配 / 状态 / 备份 / 后台循环（CacheFirst 的一部分，由 main.py 混入）。"""

import asyncio
from datetime import timedelta
import os
import re
import shutil
import time
import zipfile
from .base import logger
from . import paths as P
from . import backup_crypto
from .base import (
    _err,
)

class OpsMixin:
    async def backup_now(self):
        # 先落盘 state.json，再打包；否则刚发生的人格历史/补丁会漏进备份
        self._save_state()
        out, size, keep = await asyncio.to_thread(self._backup_sync)
        if out:
            self.backup_last = time.time()
        return out, size, keep

    def _backup_sync(self):
        try:
            path = str(self.cfg.get("backup_path") or "").strip()
            if path:
                os.makedirs(path, exist_ok=True)
            else:
                path = os.path.join(P.data, "backups")
                os.makedirs(path, exist_ok=True)
            try:
                need_mb = int(self.cfg.get("backup_min_free_mb", 200) or 0)
                free_mb = shutil.disk_usage(path).free // (1024 * 1024)
                if need_mb > 0 and free_mb < need_mb:
                    logger.warning(f"[memgrow] 备份跳过：磁盘剩余 {free_mb}MB < {need_mb}MB")
                    return None, 0, 0
            except Exception as e:
                _err.hit("_backup_sync", e, warn=True)
                pass
            stamp = self._now().strftime('%Y%m%d_%H%M%S')
            name = f"memgrow_{stamp}.zip"
            # 同一秒内连续备份（例如恢复前自动备份 + 手动备份）不能互相覆盖
            if os.path.exists(os.path.join(path, name)):
                name = f"memgrow_{stamp}_{time.time_ns() % 1000000:06d}.zip"
            out = os.path.join(path, name)
            tmp = f"{out}.{time.time_ns()}.tmp"
            keep_days = int(self.cfg.get("backup_turns_days", 30) or 0)
            cutoff_m = ""
            if keep_days > 0:
                cutoff_m = (self._now() - timedelta(days=keep_days)).strftime("%Y-%m")
            db_ok = self.store is None   # 无库时无需 memory.db
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
                for f in (P.facts, P.state, P.candidate,
                          os.path.join(P.data, "conflicts.log")):
                    if os.path.exists(f):
                        z.write(f, arcname=os.path.basename(f))
                for d in (P.log, P.diary, self.turns_dir):
                    if not os.path.isdir(d):
                        continue
                    for fn in sorted(os.listdir(d)):
                        if fn.endswith(".zip"):
                            continue
                        if (d == self.turns_dir and cutoff_m
                                and fn.endswith(".jsonl") and fn[:7] < cutoff_m):
                            continue
                        z.write(os.path.join(d, fn),
                                arcname=f"{os.path.basename(d)}/{fn}")
                if self.store:
                    tmp_db = os.path.join(P.data, f".backup-{time.time_ns()}.db")
                    try:
                        self.store.backup_to(tmp_db)
                        z.write(tmp_db, arcname="memory.db")
                        db_ok = True
                    except Exception as e:
                        logger.warning(f"[memgrow] 备份数据库失败：{e!r}")
                    finally:
                        try:
                            if os.path.exists(tmp_db):
                                os.remove(tmp_db)
                        except Exception:
                            pass
            if not db_ok:
                # 没有 memory.db 的 zip 无法恢复，不能当作成功
                try:
                    os.remove(tmp)
                except Exception:
                    pass
                logger.warning("[memgrow] 备份中止：memory.db 未写入")
                return None, 0, 0
            os.replace(tmp, out)
            # 可选加密：backup_password 非空时把 zip 加密成 .enc（明文 zip 不留盘）
            password = str(self.cfg.get("backup_password") or "").strip()
            if password:
                enc_path = out[:-4] + ".enc" if out.endswith(".zip") else out + ".enc"
                ok_enc = False
                try:
                    ok_enc = bool(backup_crypto.encrypt_file(out, enc_path, password))
                except Exception as e:
                    logger.warning(f"[memgrow] 备份加密异常：{e!r}")
                if ok_enc:
                    try:
                        os.remove(out)
                    except Exception:
                        pass
                    out = enc_path
                    logger.info(f"[memgrow] 备份已加密：{enc_path}")
                else:
                    # 不能让用户以为已经加密：明文/半截密文都删掉并返回失败
                    for _p in (out, enc_path, enc_path + ".tmp"):
                        try:
                            if os.path.exists(_p):
                                os.remove(_p)
                        except Exception:
                            pass
                    logger.warning(
                        "[memgrow] 备份加密失败，已删除明文 zip（检查 backup_password 与日志）")
                    return None, 0, 0
            try:
                os.chmod(out, 0o600)
            except Exception:
                pass
            try:
                keep = int(self.cfg.get("backup_keep", 7))
            except Exception:
                keep = 7
            # 2.3.8 起按天轮转：今天（最新一天）的全部留，其余每天只留最新一份，
            # 秒级命名下同一天多次备份不会把更早的日常备份挤掉。
            olds = sorted((f for f in os.listdir(path)
                           if f.endswith((".zip", ".enc"))
                           and (f.startswith("memgrow_")
                                or f.startswith("cache_first_"))),
                          reverse=True)
            if keep > 0 and len(olds) > keep:
                by_day = {}
                for f in olds:
                    m = re.search(r"_(\d{8})_", f)
                    day = m.group(1) if m else f
                    by_day.setdefault(day, []).append(f)
                days = sorted(by_day.keys(), reverse=True)
                keep_days = days[:keep] if days else []
                keep_set = set()
                for d in keep_days:
                    day_files = sorted(by_day[d], reverse=True)
                    if d == days[0]:
                        keep_set.update(day_files)      # 最新一天全留
                    else:
                        keep_set.add(day_files[0])       # 其余每天留最新一份
                for f in olds:
                    if f in keep_set:
                        continue
                    try:
                        os.remove(os.path.join(path, f))
                    except Exception:
                        pass
            size = os.path.getsize(out)
            logger.info(f"[memgrow] 备份完成: {out} ({size} 字节)")
            return out, size, keep
        except Exception as e:
            try:
                if "tmp" in locals() and os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
            logger.warning(f"[memgrow] 备份失败: {e!r}")
            return None, 0, 0

    async def _backup_job(self):
        out, _size, _keep = await self.backup_now()
        if out:
            self.backup_day = self._day()
            self._save_state()
            self._log_event("每日备份完成")
            self._notify(self._t("notify_backup", "💾 今日备份完成"))
        else:
            self._job_set("backup_retry", time.time() + 600)

    def _job_next(self, name: str) -> float:
        return float(self._jobs.get(name, 0) or 0)

    def _job_set(self, name: str, ts: float):
        self._jobs[name] = float(ts)

    async def job_run(self, name: str, arg: str = "") -> str:
        """手动触发一个后台任务，返回可核对的结果（仅主人/调试用）。

        这不是替代调度器，而是用来确认任务本身能不能跑通：
        调度器没触发时，先跑这里，再查 /cf_status 的 loop_ticks。
        """
        name = (name or "status").strip().lower()
        now = self._now()
        if name in ("status", "st", "状态"):
            task = getattr(self, "_task", None)
            alive = bool(task is not None and not getattr(task, "done", lambda: True)())
            last = float(getattr(self, "_loop_last_tick", 0) or 0)
            heavy = float(getattr(self, "_loop_last_heavy", 0) or 0)
            jobs = " ".join(
                f"{k}={time.strftime('%m-%d %H:%M', time.localtime(v))}"
                for k, v in sorted(self._jobs.items()) if v)
            lines = [
                f"调度循环：{'运行中' if alive else '未运行/已结束'}",
                f"心跳：{time.strftime('%H:%M:%S', time.localtime(last)) if last else '无'}"
                f"｜tick {int(getattr(self, '_loop_ticks', 0) or 0)}",
                f"上次重任务：{time.strftime('%H:%M:%S', time.localtime(heavy)) if heavy else '无'}",
                f"check_minutes={self.cfg.get('check_minutes', 10)}",
            ]
            if jobs:
                lines.append(f"job 状态：{jobs}")
            return "\n".join(lines)
        if name in ("backup", "备份"):
            out, size, _keep = await self.backup_now()
            return (f"备份完成：{os.path.basename(out)}（{size} 字节）"
                    if out else "备份失败，见 /cf_status 日志")
        if name in ("diary", "日记"):
            day = (arg or "").strip()
            if not day:
                day = self._day(now - timedelta(days=1))
            text = await self.diary_summarize(
                day, background=False, only_missing=True)
            if not text:
                return (f"日记任务未产出：{day}。"
                        "可能没有记录、已经生成过，或模型返回空；"
                        "不会标记完成，10 分钟后自动重试。")
            return f"日记任务已生成：{day}，{len(text)} 字"
        if name in ("weekly", "周记"):
            if not bool(self.cfg.get("diary_weekly_enable", False)):
                return "周记未启用：diary_weekly_enable=false"
            text = await self.diary_weekly(None)
            return (f"周记任务已执行：{len(text)} 字" if text
                    else "周记任务返回空（可能没有可写内容或模型未返回）")
        if name in ("evo", "进化"):
            before = float(getattr(self, "evo_last", 0) or 0)
            await self.evo_extract(None)
            after = float(getattr(self, "evo_last", 0) or 0)
            return (f"进化任务已执行：{'已更新' if after > before else '未更新'}"
                    f"｜事实 {len(self.facts)} 条"
                    f"｜evo_last={time.strftime('%H:%M:%S', time.localtime(after)) if after else '无'}")
        if name in ("archive", "归档"):
            if not self.store:
                return "数据库未启用，无法归档"
            days = int(self.cfg.get("memory_auto_archive_days", 60) or 0)
            if days <= 0:
                return "auto_archive_days<=0，拒绝归档"
            n = self.store.auto_archive(time.time() - days * 86400)
            self._reload_facts()
            return f"自动归档已执行：{n} 条（阈值 {days} 天）"
        return ("用法：/cf_job status|backup|diary [日期]|weekly|evo|archive"
                "（手动跑一次后台任务，不改定时配置）")

    def _prune_turns(self, days: int):
        if days <= 0:
            return
        cutoff = (self._now() - timedelta(days=days)).strftime("%Y-%m")
        try:
            for fn in os.listdir(self.turns_dir):
                if fn.endswith(".jsonl") and fn[:7] < cutoff:
                    os.remove(os.path.join(self.turns_dir, fn))
                    logger.info(f"[memgrow] 清理过期对话日志：{fn}")
        except Exception as e:
            _err.hit("_prune_turns", e, warn=True)
            pass

    async def _diary_job(self, target: str, today: str):
        if self._diary_busy:
            return
        if self._chat_recent(120):
            self._job_set("diary_retry", time.time() + 600)
            return
        self._diary_busy = True
        try:
            text = await self.diary_summarize(
                target, background=True, only_missing=True)
            expected = self._diary_expected_scopes(target)
            done = {sc for sc in expected
                    if self.store and self.store.get_episode(target, sc)}
            if not self.store and text:
                self.diary_done = today
                self._save_state()
                self._log_event(f"日记 {target} 已生成")
            elif self.store and expected and done >= expected:
                self.diary_done = today
                self._save_state()
                self._log_event(f"日记 {target} 已生成")
                self._notify(self._t("notify_diary", "📔 {day} 的日记写好了，发 /diary 查看")
                             .format(day=target))
            else:
                # 有 scope 失败/没记录：10 分钟后再补，不把整天标记完成
                if not text:
                    self._log_event(f"日记 {target} 未产出（无记录或模型空返回）")
                self._job_set("diary_retry", time.time() + 600)
        except Exception as e:
            self._job_set("diary_retry", time.time() + 600)
            logger.warning(f"[memgrow] 日记任务失败：{e!r}")
        finally:
            self._diary_busy = False

    async def _auto_profiles(self):
        try:
            if self._chat_recent(300):
                return
            rows = (self.store.facts(False)
                    if self.store and getattr(self, "_facts_windowed", False)
                    else self.facts)
            cnt = {}
            for f in rows:
                if f.get("stale"):
                    continue
                u = str(f.get("uid") or "")
                if u:
                    cnt[u] = cnt.get(u, 0) + 1
            done = set(self.profile_done or [])
            uids = [u for u, n in sorted(cnt.items(), key=lambda kv: -kv[1])
                    if n >= 5 and u not in done]
            if not uids:
                return
            batch = int(self._cfg_f("profile_build_batch", 5))
            batch = len(uids) if batch <= 0 else min(batch, 50)
            built = 0
            for u in uids[:batch]:
                await self._build_profile(u, rows)
                self.profile_done = (self.profile_done or []) + [u]
                built += 1
            self._save_state()
            logger.info(f"[memgrow] 自动画像已更新 {built} 人（剩余 {len(uids) - built}）")
        except Exception as e:
            _err.hit("_auto_profiles", e, warn=True)

    async def _weekly_job(self):
        try:
            text = await self.diary_weekly(None)
            # 成功：本周不再跑；空/失败：1 小时后再试（仍在周日窗口内）
            self._job_set("weekly", time.time() + (20 * 3600 if text else 3600))
        except Exception as e:
            self._job_set("weekly", time.time() + 3600)
            logger.warning(f"[memgrow] 周记任务失败：{e!r}")

    async def _review_job(self, week: str):
        try:
            n = await self.memory_reflect(None)
            self.review_week = week
            self._save_state()
            self._job_set("review", time.time() + 6 * 3600)
            if n:
                self._notify(self._t("notify_review",
                                      "🧹 本周记忆整理有 {n} 条建议待确认，发 /memory_review 查看")
                             .format(n=n))
                logger.info(f"[memgrow] 本周记忆整理建议 {n} 条，发 /memory_review 查看")
        except Exception as e:
            self._job_set("review", time.time() + 3600)
            logger.warning(f"[memgrow] 记忆反思任务失败：{e!r}")

    async def _run_heavy(self, now):
        today = self._day(now)
        # 日记：过了设定时刻就补做，失败 10 分钟后再试
        if bool(self.cfg.get("diary_enable", True)) and self.diary_done != today                 and not self._chat_recent(120):
            h = int(self.cfg.get("diary_hour", 6) or 0)
            m = int(self.cfg.get("diary_minute", 0) or 0)
            if (now.hour, now.minute) >= (h, m) and time.time() >= self._job_next("diary_retry"):
                target = self._day(now - timedelta(days=1))
                self._spawn(self._diary_job(target, today))
        # 进化：有日记派生时不再单独跑；只有关掉派生才用原始对话兜底
        if (bool(self.cfg.get("evo_enable", True))
                and not bool(self.cfg.get("evo_from_episode", True))
                and self.evo_due() and not self._busy_evo):
            umo = None
            self._spawn(self.evo_extract(umo))
        # 周记（默认关）：周日跑一次
        if (bool(self.cfg.get("diary_weekly_enable", False))
                and now.weekday() == 6 and time.time() >= self._job_next("weekly")
                and not self._chat_recent(120)):
            # 先占一个 1 小时的重试窗口，成功后再由 _weekly_job 推到 20 小时
            self._job_set("weekly", time.time() + 3600)
            self._spawn(self._weekly_job())
        if (bool(self.cfg.get("profile_auto_build_enable", True)) and self.store
                and self._now().strftime("%Y-%m") != self.profile_month):
            self.profile_month = self._now().strftime("%Y-%m")
            self.profile_done = []
            self._save_state()
        if (bool(self.cfg.get("profile_auto_build_enable", True)) and self.store
                and now.hour in (4, 5) and not self._chat_recent(300)):
            self._spawn(self._auto_profiles())
        if (bool(self.cfg.get("memory_review_enable", False))
                and now.weekday() == 6 and time.time() >= self._job_next("review")
                and not self._chat_recent(120)):
            week = now.strftime("%G-%V")
            if self.review_week != week:
                # 先占 1 小时重试窗口，成功后由 _review_job 推到 6 小时
                self._job_set("review", time.time() + 3600)
                self._spawn(self._review_job(week))
        # 人格候选轮询
        self.p_poll_candidate()
        # 每日维护：修剪事实、清理旧日志、整理数据库
        if time.time() >= self._job_next("maint"):
            self._job_set("maint", time.time() + 86400)
            try:
                await self._trim_facts_async()
                if bool(self.cfg.get("memory_dedup_enable", True)):
                    self._merge_near_dups()
                if bool(self.cfg.get("memory_conflict_scan_enable", True)) \
                        and time.time() >= self._job_next("conflict_scan"):
                    self._job_set("conflict_scan", time.time() + 7 * 86400)
                    self._scan_conflicts()
                self._prune_turns(int(self.cfg.get("turns_keep_days", 180) or 0))
                await self._maybe_update_style(now)
                if self.store and time.time() >= self._job_next("vacuum"):
                    self._job_set("vacuum", time.time() + 7 * 86400)
                    await asyncio.to_thread(self.store.vacuum)
                    self._db_stats_cache = (0.0, {})
                await self._snapshot_today_async()   # 每日快照（后台线程写）
                if bool(self.cfg.get("memory_auto_archive_enable", False)) and self.store:
                    days = int(self.cfg.get("memory_auto_archive_days", 60) or 0)
                    if days > 0:
                        try:
                            n = self.store.auto_archive(time.time() - days * 86400)
                            if n:
                                self._reload_facts()
                                self._log_event(f"自动归档 {n} 条久未命中的记忆")
                                logger.info(f"[memgrow] 自动归档 {n} 条")
                        except Exception as e:
                            _err.hit("auto_archive", e, warn=True)
                if self.store:
                    try:
                        pruned = self.store.prune_links(5000)
                        if pruned:
                            logger.info(f"[memgrow] 共现边裁剪 {pruned} 条")
                    except Exception as e:
                        _err.hit("prune_links", e, warn=True)
                if self._any_embed():
                    self._spawn(self._embed_missing(500))
                try:
                    crit = [r for r in _err.summary(10)
                            if r["level"] == "critical"
                            and time.time() - float(r.get("last") or 0) < 86400]
                    day = self._day()
                    umo = getattr(self, "_owner_umo", "") or ""
                    if crit and umo and getattr(self, "_err_alert_day", "") != day:
                        self._err_alert_day = day
                        txt = ("⚠ 今日运行期严重错误：" + "、".join(
                            f"{r['key']}×{r['n']}" for r in crit[:4])
                            + "\n发 /cf_status 看明细；存储类错误可 /cf_repair")
                        self._spawn(self._send_chain(umo, txt))
                except Exception as e:
                    _err.hit("err_alert", e, warn=False)
                logger.info("[memgrow] 每日维护完成")
            except Exception as e:
                logger.warning(f"[memgrow] 每日维护失败：{e!r}")
            self._write_status_file()

    async def _loop(self):
        last_heavy = 0.0
        self._loop_started_at = time.time()
        self._loop_ticks = 0
        self._loop_last_tick = 0.0
        self._loop_last_heavy = 0.0
        while True:
            try:
                await asyncio.sleep(60)
                now = self._now()
                self._loop_ticks = int(getattr(self, "_loop_ticks", 0) or 0) + 1
                self._loop_last_tick = time.time()
                # 备份：到点补做，失败 10 分钟后再试
                if bool(self.cfg.get("backup_enable", True)) and self.backup_day != self._day(now):
                    bh = int(self._cfg_f("backup_hour", 4))
                    if now.hour >= bh and time.time() >= self._job_next("backup_retry"):
                        self._spawn(self._backup_job())
                # 每日自我反思：只写 current，默认关
                if bool(self.cfg.get("self_reflect_enable", False)) and self.store \
                        and not getattr(self, "_reflect_busy", False):
                    day_r = self._day(now)
                    try:
                        last_r = self.store.get_meta("self_reflect_day")
                    except Exception:
                        last_r = ""
                    if last_r != day_r and now.hour >= int(self._cfg_f("self_reflect_hour", 4)):
                        try:
                            self.store.set_meta("self_reflect_day", day_r)
                        except Exception:
                            pass
                        self._spawn(self._self_reflect_job(day_r))
                heavy = max(1, int(self.cfg.get("check_minutes", 10) or 10)) * 60
                if time.time() - last_heavy >= heavy:
                    last_heavy = time.time()
                    self._loop_last_heavy = last_heavy
                    await self._run_heavy(now)
            except asyncio.CancelledError:
                return
            except Exception as e:
                logger.warning(f"[memgrow] 后台循环异常：{e!r}")
