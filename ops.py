# -*- coding: utf-8 -*-
"""LLM 调用 / 注入分配 / 状态 / 备份 / 提醒 / 后台循环（CacheFirst 的一部分，由 main.py 混入）。"""

import asyncio
import os
import re
import shutil
import time
import zipfile
from datetime import datetime, timedelta
from astrbot.api import logger
from . import paths as P
from . import backup_crypto
from .core import (
    _err,
    Comp,
    MessageChain,
)

class OpsMixin:
    async def _send_chain(self, umo: str, text: str) -> bool:
        """主动发送纯文本到指定会话（提醒 / 通知 / 告警共用）。返回是否成功。"""
        body = str(text or "")
        if not umo or not body.strip():
            return False
        try:
            if MessageChain is None or Comp is None:
                return False
            chain = MessageChain([Comp.Plain(body)])
            ok = await self.context.send_message(umo, chain)
            return bool(ok)
        except Exception as e:
            _err.hit("send_chain", e, warn=True)
            return False

    async def backup_now(self):
        out, size, keep = await asyncio.to_thread(self._backup_sync)
        if out:
            self.backup_last = time.time()
            self._save_state()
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
                if backup_crypto.encrypt_file(out, enc_path, password):
                    try:
                        os.remove(out)
                    except Exception:
                        pass
                    out = enc_path
                    logger.info(f"[memgrow] 备份已加密：{enc_path}")
                else:
                    # 不能让用户以为已经加密：删除明文 zip 并返回失败
                    try:
                        os.remove(out)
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

    _WEEKDAYS = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}

    def _parse_remind(self, arg: str):
        """解析提醒，返回 (触发时间戳, 内容, 周期) —— 周期为 ""/"daily"/"weekday:N"。"""
        arg = (arg or "").strip()
        now = self._now()
        m = re.match(r"(每周|每天)\s*(?:([一二三四五六日天])\s*)?(\d{1,2}):(\d{2})\s*(.*)", arg)
        if m:
            kind, wd, text = m.group(1), m.group(2), m.group(5).strip()
            h, mi = int(m.group(3)), int(m.group(4))
            if not text or not (0 <= h <= 23 and 0 <= mi <= 59):
                return None
            if kind == "每周" and not wd:
                return None
            if kind == "每天":
                t = now.replace(hour=h, minute=mi, second=0, microsecond=0)
                if t <= now:
                    t = t + timedelta(days=1)
                return t.timestamp(), text, "daily"
            target = (self._WEEKDAYS[wd] - now.weekday()) % 7
            cand = (now + timedelta(days=target)).replace(
                hour=h, minute=mi, second=0, microsecond=0)
            if cand <= now:
                cand = cand + timedelta(days=7)
            return cand.timestamp(), text, f"weekday:{self._WEEKDAYS[wd]}"
        m = re.match(r"(\d{1,2}):(\d{2})\s*(.*)", arg)
        if m:
            h, mi = int(m.group(1)), int(m.group(2))
            text = m.group(3).strip()
            if not text or not (0 <= h <= 23 and 0 <= mi <= 59):
                return None
            t = now.replace(hour=h, minute=mi, second=0, microsecond=0)
            if t <= now:
                t = t + timedelta(days=1)
            return t.timestamp(), text, ""
        for pat, mult in ((r"(\d+)\s*分钟?后\s*(.*)", 60),
                          (r"(\d+)\s*小时(?:钟)?后?\s*(.*)", 3600),
                          (r"(\d+)\s*天后?\s*(.*)", 86400)):
            m = re.match(pat, arg)
            if m:
                text = m.group(2).strip()
                if not text:
                    return None
                return time.time() + int(m.group(1)) * mult, text, ""
        return None

    def _next_repeat_at(self, prev: float, repeat: str) -> float:
        """周期提醒触发后的下一次时间：daily +1 天；weekday:N +7 天（保持原时刻）。"""
        if not repeat:
            return 0.0
        try:
            dt = datetime.fromtimestamp(float(prev or 0), self._tz())
        except Exception:
            dt = self._now()
        if repeat == "daily":
            return (dt + timedelta(days=1)).timestamp()
        if repeat.startswith("weekday:"):
            return (dt + timedelta(days=7)).timestamp()
        return 0.0

    def _next_repeat_future(self, prev: float, repeat: str) -> float:
        """周期提醒的「下一个未来时刻」：停机补跑时直接跳到最近一次未来，不连发。"""
        nxt = self._next_repeat_at(prev, repeat)
        if not nxt:
            return 0.0
        now = time.time()
        tries = 0
        while nxt <= now and tries < 5000:
            nxt = self._next_repeat_at(nxt, repeat)
            tries += 1
            if not nxt:
                return 0.0
        return nxt

    async def _fire_one(self, r):
        try:
            ok = await self._send_chain(r.get("umo", ""),
                                        f"⏰ 提醒：{r.get('text', '')}")
            if ok:
                r["tries"] = 0
                r.pop("retry_at", None)
                repeat = r.get("repeat") or ""
                rescheduled = False
                if repeat:
                    try:
                        nxt = self._next_repeat_future(
                            float(r.get("at", 0) or 0), repeat)
                        if nxt:
                            r["at"] = nxt
                            rescheduled = True
                    except Exception:
                        pass
                if not rescheduled:
                    r["done"] = True
                    self.reminders = [x for x in self.reminders if x is not r]
            else:
                tries = int(r.get("tries", 0)) + 1
                r["tries"] = tries
                repeat = r.get("repeat") or ""
                if repeat:
                    # 周期提醒不能因平台短暂断连被删：失败先退避重试，
                    # 连续 3 次失败就跳到下一个周期（不补发、不连发）
                    if tries >= 3:
                        nxt = 0.0
                        try:
                            nxt = self._next_repeat_future(
                                float(r.get("at", 0) or 0), repeat)
                        except Exception:
                            pass
                        if nxt:
                            r["at"] = nxt
                            r["tries"] = 0
                            r.pop("retry_at", None)
                            self._log_event(
                                f"周期提醒发送失败 3 次，已顺延到下一次：{r.get('text','')[:20]}")
                        else:
                            r["done"] = True
                            self.reminders = [x for x in self.reminders if x is not r]
                    else:
                        r["retry_at"] = time.time() + 60 * tries
                elif tries >= 3:
                    r["done"] = True
                    self.reminders = [x for x in self.reminders if x is not r]
                    self._log_event(f"提醒发送失败 3 次，已停止：{r.get('text','')[:20]}")
                    self._notify(
                        f"⏰ 提醒「{str(r.get('text') or '')[:30]}」连续 3 次发送失败，已停止。")
                else:
                    r["retry_at"] = time.time() + 60 * tries
        except Exception as e:
            _err.hit("fire_reminder", e, warn=True)
        finally:
            r.pop("firing", None)   # 任何路径都清掉，避免这条提醒被永久跳过
            self._save_state()

    def _fire_reminders(self):
        try:
            now = time.time()
            for r in list(self.reminders):
                if r.get("done") or r.get("firing"):
                    continue
                if float(r.get("at", 0) or 0) > now:
                    continue
                if float(r.get("retry_at", 0) or 0) > now:
                    continue
                r["firing"] = True
                self._spawn(self._fire_one(r))
        except Exception as e:
            logger.warning(f"[memgrow] 提醒触发失败: {e!r}")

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
        while True:
            try:
                await asyncio.sleep(60)
                now = self._now()
                if bool(self.cfg.get("remind_enable", True)):
                    self._fire_reminders()
                # 备份：到点补做，失败 10 分钟后再试
                if bool(self.cfg.get("backup_enable", True)) and self.backup_day != self._day(now):
                    bh = int(self._cfg_f("backup_hour", 4))
                    if now.hour >= bh and time.time() >= self._job_next("backup_retry"):
                        self._spawn(self._backup_job())
                heavy = max(1, int(self.cfg.get("check_minutes", 10) or 10)) * 60
                if time.time() - last_heavy >= heavy:
                    last_heavy = time.time()
                    await self._run_heavy(now)
            except asyncio.CancelledError:
                return
            except Exception as e:
                logger.warning(f"[memgrow] 后台循环异常：{e!r}")
