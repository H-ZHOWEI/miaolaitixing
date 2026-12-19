import sys
import json
import os
import re
import time
import hashlib
import tempfile
import subprocess
import urllib.request
import ssl
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime
import winreg
import shutil
import ctypes
from PyQt5.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout,
                             QHBoxLayout, QLabel, QLineEdit, QPushButton,
                             QTabWidget, QListWidget, QListWidgetItem,
                             QCheckBox, QMessageBox, QDateTimeEdit,
                             QInputDialog, QMenu, QAction, QSplitter, QStyle,
                             QSystemTrayIcon, QMenu, QDialog, QTextBrowser,
                             QComboBox, QGraphicsOpacityEffect, QProgressBar,
                             QFrame)
from PyQt5.QtCore import Qt, QDateTime, QTimer, QPoint, QThread, pyqtSignal, QCoreApplication, QUrl, QObject
from PyQt5.QtGui import QFont, QIcon, QColor, QDesktopServices

DT_FMT = "%Y年%m月%d日%H时%M分"

# ---------- 更新功能配置（清单直链 + 镜像） ----------
APP_VERSION = "1.1.1"
REPO_RAW = "https://raw.githubusercontent.com/H-ZHOWEI/miaolaitixing/main"
VERSION_URLS = [
    f"{REPO_RAW}/version.json?_t=",
    "https://ghproxy.net/https://raw.githubusercontent.com/H-ZHOWEI/miaolaitixing/main/version.json?_t=",
    "https://gh-proxy.com/https://raw.githubusercontent.com/H-ZHOWEI/miaolaitixing/main/version.json?_t=",
]
DOWNLOAD_MIRRORS = [
    ("raw", f"{REPO_RAW}/dist/%E5%96%B5%E6%9D%A5%E6%8F%90%E9%86%92.exe"),
    ("ghproxy.net", "https://ghproxy.net/https://raw.githubusercontent.com/H-ZHOWEI/miaolaitixing/main/dist/%E5%96%B5%E6%9D%A5%E6%8F%90%E9%86%92.exe"),
    ("gh-proxy.com", "https://gh-proxy.com/https://raw.githubusercontent.com/H-ZHOWEI/miaolaitixing/main/dist/%E5%96%B5%E6%9D%A5%E6%8F%90%E9%86%92.exe"),
    ("github.com/raw", "https://github.com/H-ZHOWEI/miaolaitixing/raw/main/dist/%E5%96%B5%E6%9D%A5%E6%8F%90%E9%86%92.exe"),
]
UPDATE_SETTINGS_KEY = r"Software\MiaoReminder\Settings"
UPDATE_URL_OVERRIDE_VAL = "UpdateUrlOverride"
DND_ENABLED_VAL = "DndEnabled"
DND_START_VAL = "DndStart"
DND_END_VAL = "DndEnd"


def reg_get(name, default=None):
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, UPDATE_SETTINGS_KEY, 0, winreg.KEY_READ)
        try:
            value, _ = winreg.QueryValueEx(key, name)
            return value
        finally:
            winreg.CloseKey(key)
    except Exception:
        return default


def reg_set(name, value, value_type=winreg.REG_SZ):
    try:
        key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, UPDATE_SETTINGS_KEY)
        winreg.SetValueEx(key, name, 0, value_type, value)
        winreg.CloseKey(key)
    except Exception as e:
        print(f"写设置失败 {name}: {e}")


def get_dnd_config():
    """返回 (enabled, start_hour, end_hour)。默认关闭，22:00-08:00。"""
    try:
        enabled = bool(reg_get(DND_ENABLED_VAL, 0))
        start = int(reg_get(DND_START_VAL, 22))
        end = int(reg_get(DND_END_VAL, 8))
        return enabled, start, end
    except Exception:
        return False, 22, 8


def in_dnd_window(now, start, end):
    """判断 now 是否落在免打扰时段（支持跨零点）。返回 (是否免打扰, 结束时刻datetime)。"""
    h = now.hour
    if start == end:
        return False, now
    if start < end:
        inside = start <= h < end
    else:  # 跨零点
        inside = h >= start or h < end
    if not inside:
        return False, now
    end_dt = now.replace(hour=end, minute=0, second=0, microsecond=0)
    if end <= start and now.hour >= start:  # 跨零点且现在是上半段，结束在次日
        end_dt += datetime.timedelta(days=1)
    return True, end_dt


def _version_tuple(v):
    try:
        return tuple(int(x) for x in re.findall(r'\d+', v))
    except Exception:
        return (0,)


def make_opener(timeout):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx)), timeout


def fmt_time_safe(s):
    """把多种常见写法归一到 DT_FMT，失败返回 None。"""
    if not s:
        return None
    s = str(s).strip()
    try:
        return datetime.datetime.strptime(s, DT_FMT).strftime(DT_FMT)
    except Exception:
        pass
    patterns = [
        (r'(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})[ T](\d{1,2}):(\d{2})', 'ymdhm'),
        (r'(\d{4})年(\d{1,2})月(\d{1,2})日\s*(\d{1,2})[:时](\d{1,2})', 'ymdhm'),
        (r'(\d{1,2})[-/.](\d{1,2})[ T](\d{1,2}):(\d{2})', 'mdhm'),
        (r'(\d{1,2})月(\d{1,2})日\s*(\d{1,2})[:时](\d{1,2})', 'mdhm'),
    ]
    now = datetime.datetime.now()
    for pat, kind in patterns:
        m = re.search(pat, s)
        if not m:
            continue
        try:
            g = [int(x) for x in m.groups()]
            if kind == 'ymdhm':
                y, mo, d, h, mi = g
            else:
                mo, d, h, mi = g
                y = now.year
                if mo < now.month:
                    y += 1
            return datetime.datetime(y, mo, d, h, mi).strftime(DT_FMT)
        except Exception:
            continue
    return None


_WEEK_CN = {'一': 0, '二': 1, '三': 2, '四': 3, '五': 4, '六': 5, '日': 6, '天': 6,
            '1': 0, '2': 1, '3': 2, '4': 3, '5': 4, '6': 5, '7': 6}


def parse_natural_datetime(text, base=None):
    """解析中文自然语言时间，返回 (DT_FMT 字符串, 剩余备注) 或 (None, 原文)。"""
    if base is None:
        base = datetime.datetime.now()
    if not text:
        return None, text
    s = str(text).strip()
    dt = None
    dt_from_relative = False
    rest = s

    def strip(seg):
        nonlocal rest
        rest = rest.replace(seg, ' ', 1)

    # 1) 相对时间：N分钟后 / N小时后（必须带“后”）
    m = re.search(r'(\d+)\s*(小时后|小时|分钟后|分钟)\s*后', s)
    if m:
        n = int(m.group(1))
        unit = m.group(2)
        dt = base + (datetime.timedelta(hours=n) if '小时' in unit else datetime.timedelta(minutes=n))
        dt = dt.replace(second=0, microsecond=0)
        dt_from_relative = True
        strip(m.group(0))

    # 2) 时段词：上午/下午/晚上…（先记下，稍后作用于小时）
    hour = minute = None
    period = None
    pm = re.search(r'(凌晨|早上|上午|中午|下午|傍晚|晚上|夜里)', rest)
    if pm:
        period = pm.group(1)
        strip(pm.group(0))

    # 3) 具体时刻。优先“X点半/X点半”，其次“X点Y分 / X:Y”
    half = re.search(r'(\d{1,2})\s*点\s*半', rest)
    if half and not dt_from_relative:
        hour = int(half.group(1))
        minute = 30
        strip(half.group(0))
    else:
        tm = re.search(r'(\d{1,2})\s*[:：点时]\s*(\d{1,2})?\s*分?', rest)
        if tm and not dt_from_relative:
            hour = int(tm.group(1))
            minute = int(tm.group(2)) if tm.group(2) else 0
            strip(tm.group(0))

    if hour is not None:
        if period in ('下午', '傍晚', '晚上', '夜里') and hour < 12:
            hour += 12
        elif period == '中午' and hour < 12:
            hour = 12
        elif period == '凌晨' and hour == 12:
            hour = 0

    # 4) 日期词（仅在相对时间没给出日期时解析）
    if dt is None:
        dm = re.search(r'(今天|今日|明天|明日|后天|大后天)', rest)
        # 前缀与“周/星期/礼拜”合并，整体剥离，避免残留“下”
        week = re.search(r'(下下周|下个星期|下星期|下周|本周|这周|周|星期|礼拜)\s*([一二三四五六日天1-7])', rest)
        date_m = re.search(r'(\d{1,2})\s*月\s*(\d{1,2})\s*日?', rest)

        if week:
            prefix = week.group(1) or ''
            wd = _WEEK_CN.get(week.group(2), 0)
            today_wd = base.weekday()
            delta = (wd - today_wd) % 7
            if delta == 0:
                delta = 7  # “周一/下周一”指下一个周一，不是今天
            if '下下' in prefix:
                delta += 7  # 下下周：再多一周
            target = base.date() + datetime.timedelta(days=delta)
            dt = datetime.datetime(target.year, target.month, target.day)
            strip(week.group(0))
        elif date_m:
            mo, d = int(date_m.group(1)), int(date_m.group(2))
            y = base.year
            try:
                cand = datetime.datetime(y, mo, d)
                if cand < base - datetime.timedelta(days=1):
                    cand = datetime.datetime(y + 1, mo, d)
                dt = cand
                strip(date_m.group(0))
            except Exception:
                dt = None
        elif dm:
            word = dm.group(1)
            off = {'今天': 0, '今日': 0, '明天': 1, '明日': 1, '后天': 2, '大后天': 3}[word]
            d = base.date() + datetime.timedelta(days=off)
            dt = datetime.datetime(d.year, d.month, d.day)
            strip(dm.group(0))

    if dt is None and hour is None:
        return None, s

    # 5) 组装：相对时间自带时分，不被默认小时覆盖
    if dt is None:
        dt = base.replace(hour=0, minute=0, second=0, microsecond=0)
    if hour is not None:
        dt = dt.replace(hour=hour, minute=(minute or 0), second=0, microsecond=0)
    elif not dt_from_relative:
        dt = dt.replace(hour=9, minute=0, second=0, microsecond=0)  # 只给日期时默认上午9点

    # 6) 若过去则顺延到明天（相对时间不再顺延）
    if not dt_from_relative and dt <= base and dt.date() == base.date():
        dt += datetime.timedelta(days=1)

    note = re.sub(r'\s+', ' ', rest).strip(' ,，。.、')
    return dt.strftime(DT_FMT), (note or s)


def format_task_time(task):
    try:
        task_datetime = datetime.datetime.strptime(task.datetime_str, "%Y年%m月%d日%H时%M分")
        current_time = datetime.datetime.now()
        delta = task_datetime - current_time

        if delta.total_seconds() <= 0:
            return "(已到期)"

        total_seconds = int(delta.total_seconds())

        if total_seconds < 60:
            return f"剩余: {total_seconds}秒"
        else:
            days, remainder = divmod(total_seconds, 86400)
            hours, remainder = divmod(remainder, 3600)
            minutes, _ = divmod(remainder, 60)

            if days > 0:
                return f"剩余: {days}天"
            elif hours > 0:
                return f"剩余: {hours}小时{minutes}分钟"
            else:
                return f"剩余: {minutes}分钟"
    except Exception as e:
        print(f"格式化任务时间出错: {e}")
        return ""


class ReminderThread(QThread):
    reminder_triggered = pyqtSignal(str, str)
    expired_tasks_alert = pyqtSignal(list)

    def __init__(self, task_manager):
        super().__init__()
        self.task_manager = task_manager
        self.running = True
        self.triggered_tasks = set()
        self.later_time = 5 * 60
        self.viewed_expired_tasks = []
        self.deferred = {}   # (datetime,note) -> 到期触发时刻，免打扰时段内延后弹出

    def set_later_time(self, minutes):
        self.later_time = minutes * 60

    def check_expired_tasks(self):
        current_time = datetime.datetime.now()
        self.expired_tasks = []
        for task in self.task_manager.get_tasks('pending'):
            try:
                task_time = datetime.datetime.strptime(task.datetime_str, "%Y年%m月%d日%H时%M分")
                if task_time < current_time:
                    self.expired_tasks.append(task)
            except Exception as e:
                print(f"解析任务时间出错: {e}")

        for task in self.expired_tasks:
            task_id = (task.datetime_str, task.note)
            if task_id not in self.triggered_tasks:
                self.reminder_triggered.emit(task.note, task.datetime_str)
                self.triggered_tasks.add(task_id)

    def run(self):
        while self.running:
            current_time = datetime.datetime.now()
            dnd_on, dnd_start, dnd_end = get_dnd_config()
            in_dnd, dnd_end_dt = in_dnd_window(current_time, dnd_start, dnd_end) if dnd_on else (False, current_time)

            for task in self.task_manager.get_tasks('pending'):
                try:
                    task_time = datetime.datetime.strptime(task.datetime_str, DT_FMT)
                    task_id = (task.datetime_str, task.note)
                    if task_time > current_time or task_id in self.triggered_tasks:
                        continue
                    if in_dnd:
                        # 免打扰：不弹窗，登记到时段结束再提醒
                        if task_id not in self.deferred:
                            self.deferred[task_id] = dnd_end_dt
                        continue
                    self.reminder_triggered.emit(task.note, task.datetime_str)
                    self.triggered_tasks.add(task_id)
                except Exception as e:
                    print(f"处理任务时出错: {e}")

            # 到时段结束后，把延后的提醒补发出来
            if self.deferred and not in_dnd:
                for task_id, due in list(self.deferred.items()):
                    if current_time >= due:
                        self.deferred.pop(task_id, None)
                        if task_id not in self.triggered_tasks:
                            self.reminder_triggered.emit(task_id[1], task_id[0])
                            self.triggered_tasks.add(task_id)

            # 分段休眠，让退出更及时
            for _ in range(10):
                if not self.running:
                    break
                self.msleep(1000)


class Task:
    def __init__(self, datetime_str, note, completed=False, cycle_type='none', day_type=None):
        self.datetime_str = datetime_str
        self.note = note
        self.completed = completed
        self.cycle_type = cycle_type          # 'none','daily','weekly','monthly','yearly'
        self.day_type = day_type              # 'first' or 'last' or None

    def to_dict(self):
        return {
            'datetime': self.datetime_str,
            'note': self.note,
            'completed': self.completed,
            'cycle_type': self.cycle_type,
            'day_type': self.day_type
        }

    @staticmethod
    def from_dict(data):
        return Task(
            data['datetime'],
            data['note'],
            data.get('completed', False),
            data.get('cycle_type', 'none'),
            data.get('day_type', None)        # 兼容旧数据
        )

    def get_next_time(self):
        if self.cycle_type == 'none':
            return None

        try:
            current_time = datetime.datetime.strptime(self.datetime_str, "%Y年%m月%d日%H时%M分")
        except Exception as e:
            print(f"解析任务时间出错: {e}")
            return None

        if self.cycle_type == 'daily':
            return current_time + datetime.timedelta(days=1)
        elif self.cycle_type == 'weekly':
            return current_time + datetime.timedelta(weeks=1)
        elif self.cycle_type == 'monthly':
            if self.day_type == 'first':
                # 下个月的第一天
                year = current_time.year
                month = current_time.month + 1
                if month > 12:
                    year += 1
                    month = 1
                return current_time.replace(year=year, month=month, day=1,
                                            hour=current_time.hour, minute=current_time.minute)
            elif self.day_type == 'last':
                # 下个月的最后一天
                year = current_time.year
                month = current_time.month + 1
                if month > 12:
                    year += 1
                    month = 1
                # 计算该月的最后一天
                if month == 12:
                    next_year = year + 1
                    next_month = 1
                else:
                    next_year = year
                    next_month = month + 1
                last_day = (datetime.datetime(next_year, next_month, 1) - datetime.timedelta(days=1)).day
                return current_time.replace(year=year, month=month, day=last_day,
                                            hour=current_time.hour, minute=current_time.minute)
            else:
                return Task.add_months(current_time, 1)
        elif self.cycle_type == 'yearly':
            if self.day_type == 'first':
                # 下一年的1月1日
                return current_time.replace(year=current_time.year + 1, month=1, day=1,
                                            hour=current_time.hour, minute=current_time.minute)
            elif self.day_type == 'last':
                # 下一年的12月31日
                return current_time.replace(year=current_time.year + 1, month=12, day=31,
                                            hour=current_time.hour, minute=current_time.minute)
            else:
                return current_time.replace(year=current_time.year + 1)
        return None

    @staticmethod
    def add_months(source_date, months):
        month = source_date.month - 1 + months
        year = source_date.year + month // 12
        month = month % 12 + 1
        day = source_date.day
        try:
            return source_date.replace(year=year, month=month, day=day)
        except ValueError:
            next_month = month + 1 if month < 12 else 1
            next_year = year if month < 12 else year + 1
            last_day = (datetime.datetime(next_year, next_month, 1) - datetime.timedelta(days=1)).day
            return source_date.replace(year=year, month=month, day=last_day)

    def get_next_occurrence(self, base_datetime=None):
        """根据基准时间（默认为当前时间）计算下一次周期发生的时间（≥基准时间）"""
        if base_datetime is None:
            base_datetime = datetime.datetime.now()
        # 原任务的时间（时分）
        orig_time = datetime.datetime.strptime(self.datetime_str, "%Y年%m月%d日%H时%M分")
        hour, minute = orig_time.hour, orig_time.minute

        if self.cycle_type == 'daily':
            candidate = base_datetime.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if candidate < base_datetime:
                candidate += datetime.timedelta(days=1)
            return candidate

        elif self.cycle_type == 'weekly':
            target_weekday = orig_time.weekday()  # 原任务星期几
            days_ahead = target_weekday - base_datetime.weekday()
            if days_ahead < 0 or (days_ahead == 0 and base_datetime.time() >= orig_time.time()):
                days_ahead += 7
            candidate = base_datetime.replace(hour=hour, minute=minute, second=0, microsecond=0)
            candidate += datetime.timedelta(days=days_ahead)
            return candidate

        elif self.cycle_type == 'monthly':
            if self.day_type == 'first':
                candidate = base_datetime.replace(day=1, hour=hour, minute=minute, second=0, microsecond=0)
                if candidate < base_datetime:
                    # 下个月第一天
                    if candidate.month == 12:
                        candidate = candidate.replace(year=candidate.year + 1, month=1)
                    else:
                        candidate = candidate.replace(month=candidate.month + 1)
                return candidate
            elif self.day_type == 'last':
                # 当前月最后一天
                if base_datetime.month == 12:
                    next_year, next_month = base_datetime.year + 1, 1
                else:
                    next_year, next_month = base_datetime.year, base_datetime.month + 1
                last_day = (datetime.datetime(next_year, next_month, 1) - datetime.timedelta(days=1)).day
                candidate = base_datetime.replace(day=last_day, hour=hour, minute=minute, second=0, microsecond=0)
                if candidate < base_datetime:
                    # 下个月最后一天
                    if base_datetime.month == 12:
                        next_year2, next_month2 = base_datetime.year + 1, 1
                    else:
                        next_year2, next_month2 = base_datetime.year, base_datetime.month + 1
                    if next_month2 == 12:
                        temp = datetime.datetime(next_year2, next_month2, 1)
                    else:
                        temp = datetime.datetime(next_year2, next_month2, 1)
                    last_day_next = (temp + datetime.timedelta(days=32)).replace(day=1) - datetime.timedelta(days=1)
                    candidate = temp.replace(day=last_day_next.day, hour=hour, minute=minute, second=0, microsecond=0)
                return candidate
            else:
                target_day = orig_time.day
                # 当前月的该日
                try:
                    candidate = base_datetime.replace(day=target_day, hour=hour, minute=minute, second=0, microsecond=0)
                except ValueError:
                    # 该月无此日，取最后一天
                    if base_datetime.month == 12:
                        next_year, next_month = base_datetime.year + 1, 1
                    else:
                        next_year, next_month = base_datetime.year, base_datetime.month + 1
                    last_day = (datetime.datetime(next_year, next_month, 1) - datetime.timedelta(days=1)).day
                    candidate = base_datetime.replace(day=last_day, hour=hour, minute=minute, second=0, microsecond=0)
                if candidate < base_datetime:
                    # 下个月同一天
                    if base_datetime.month == 12:
                        next_year, next_month = base_datetime.year + 1, 1
                    else:
                        next_year, next_month = base_datetime.year, base_datetime.month + 1
                    try:
                        candidate = datetime.datetime(next_year, next_month, target_day, hour, minute)
                    except ValueError:
                        if next_month == 12:
                            next_year2, next_month2 = next_year + 1, 1
                        else:
                            next_year2, next_month2 = next_year, next_month + 1
                        last_day = (datetime.datetime(next_year2, next_month2, 1) - datetime.timedelta(days=1)).day
                        candidate = datetime.datetime(next_year, next_month, last_day, hour, minute)
                return candidate

        elif self.cycle_type == 'yearly':
            if self.day_type == 'first':
                candidate = base_datetime.replace(month=1, day=1, hour=hour, minute=minute, second=0, microsecond=0)
                if candidate < base_datetime:
                    candidate = candidate.replace(year=candidate.year + 1)
                return candidate
            elif self.day_type == 'last':
                candidate = base_datetime.replace(month=12, day=31, hour=hour, minute=minute, second=0, microsecond=0)
                if candidate < base_datetime:
                    candidate = candidate.replace(year=candidate.year + 1)
                return candidate
            else:
                target_month, target_day = orig_time.month, orig_time.day
                try:
                    candidate = base_datetime.replace(month=target_month, day=target_day, hour=hour, minute=minute,
                                                      second=0, microsecond=0)
                except ValueError:
                    if target_month == 12:
                        next_year, next_month = base_datetime.year + 1, 1
                    else:
                        next_year, next_month = base_datetime.year, target_month + 1
                    last_day = (datetime.datetime(next_year, next_month, 1) - datetime.timedelta(days=1)).day
                    candidate = base_datetime.replace(month=target_month, day=last_day, hour=hour, minute=minute,
                                                      second=0, microsecond=0)
                if candidate < base_datetime:
                    candidate = candidate.replace(year=candidate.year + 1)
                return candidate
        return None

class TaskManager:
    def __init__(self, file_path=None):
        if getattr(sys, 'frozen', False):
            self.base_dir = os.path.dirname(sys.executable)
        else:
            self.base_dir = os.path.dirname(os.path.abspath(__file__))

        self.file_path = file_path or os.path.join(self.base_dir, "tasks.json")
        self.backup_dir = os.path.join(self.base_dir, "backups")
        self.tasks = []
        self._safe_migrate()
        self.load_tasks()
        self._daily_snapshot()

    def _safe_migrate(self):
        """迁移旧数据时也不覆盖已存在的新数据，避免两份 tasks.json 互相踩。"""
        if os.path.exists(self.file_path):
            return
        for candidate in (os.path.join(os.getcwd(), "tasks.json"),
                          os.path.join(self.base_dir, "tasks.json")):
            if os.path.exists(candidate) and os.path.abspath(candidate) != os.path.abspath(self.file_path):
                self.copy_data(candidate)
                break

    def _daily_snapshot(self):
        """每天首次运行生成一份快照，只保留最近 7 份，防止误删/损坏无法回滚。"""
        try:
            os.makedirs(self.backup_dir, exist_ok=True)
            today = datetime.datetime.now().strftime("%Y%m%d")
            snap = os.path.join(self.backup_dir, f"tasks_{today}.json")
            if os.path.exists(self.file_path) and not os.path.exists(snap):
                shutil.copy2(self.file_path, snap)
                print(f"创建每日快照: {snap}")
            snaps = sorted(f for f in os.listdir(self.backup_dir)
                           if f.startswith("tasks_") and f.endswith(".json"))
            while len(snaps) > 7:
                os.remove(os.path.join(self.backup_dir, snaps.pop(0)))
        except Exception as e:
            print(f"每日快照失败: {e}")

    def _restore_from_backup(self):
        candidates = [self.file_path + ".bak"]
        try:
            snaps = sorted((os.path.join(self.backup_dir, f) for f in os.listdir(self.backup_dir)
                            if f.startswith("tasks_") and f.endswith(".json")), reverse=True)
            candidates.extend(snaps)
        except Exception:
            pass
        for path in candidates:
            if not os.path.exists(path):
                continue
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                self.tasks = [Task.from_dict(d) for d in data]
                print(f"已从备份恢复: {path}")
                return True
            except Exception as e:
                print(f"备份 {path} 恢复失败: {e}")
        return False

    def migrate_old_data(self):
        old_path_cwd = os.path.join(os.getcwd(), "tasks.json")
        old_path_prog = os.path.join(self.base_dir, "tasks.json")

        if not os.path.exists(self.file_path):
            if os.path.exists(old_path_cwd):
                self.copy_data(old_path_cwd)
            elif os.path.exists(old_path_prog):
                self.copy_data(old_path_prog)

    def copy_data(self, source_path):
        try:
            shutil.copy2(source_path, self.file_path)
            print(f"迁移任务数据: {source_path} -> {self.file_path}")
        except Exception as e:
            print(f"迁移任务数据失败: {e}")

    def load_tasks(self):
        if not os.path.exists(self.file_path):
            self.tasks = []
            return
        try:
            with open(self.file_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            loaded, skipped = [], 0
            for item in data:
                try:
                    task = Task.from_dict(item)
                    if fmt_time_safe(task.datetime_str) is None:
                        skipped += 1
                        continue
                    loaded.append(task)
                except Exception as e:
                    skipped += 1
                    print(f"跳过损坏条目: {e}")
            self.tasks = loaded
            print(f"从 {self.file_path} 加载了 {len(loaded)} 个任务" + (f"，跳过 {skipped} 条损坏数据" if skipped else ""))
            if skipped and not loaded:
                self._restore_from_backup()
            self.sort_tasks()
        except Exception as e:
            print(f"加载任务出错: {e}")
            if not self._restore_from_backup():
                self.tasks = []

    def save_tasks(self):
        """先写临时文件并刷盘，再原子替换；替换前保留 .bak。任何中途失败都不破坏原文件。"""
        try:
            self.sort_tasks()
            data = [task.to_dict() for task in self.tasks]
            fd, tmp_path = tempfile.mkstemp(prefix="tasks_", suffix=".tmp", dir=self.base_dir)
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                if os.path.exists(self.file_path):
                    try:
                        shutil.copy2(self.file_path, self.file_path + ".bak")
                    except Exception as e:
                        print(f"写 .bak 失败: {e}")
                os.replace(tmp_path, self.file_path)
            finally:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except Exception:
                        pass
        except Exception as e:
            print(f"保存任务出错: {e}")

    def add_task(self, task):
        self.tasks.append(task)
        self.sort_tasks()
        self.save_tasks()

    def update_task(self, index, task):
        if 0 <= index < len(self.tasks):
            self.tasks[index] = task
            self.sort_tasks()
            self.save_tasks()

    def delete_task(self, index):
        if 0 <= index < len(self.tasks):
            del self.tasks[index]
            self.save_tasks()

    def toggle_task_status(self, index):
        if 0 <= index < len(self.tasks):
            self.tasks[index].completed = not self.tasks[index].completed
            self.sort_tasks()
            self.save_tasks()

    def get_tasks(self, filter_type='all'):
        if filter_type == 'pending':
            return [task for task in self.tasks if not task.completed]
        elif filter_type == 'completed':
            return [task for task in self.tasks if task.completed]
        return self.tasks

    def sort_tasks(self):
        def sort_key(x):
            try:
                dt = datetime.datetime.strptime(x.datetime_str, DT_FMT) if x.datetime_str else datetime.datetime.max
            except Exception:
                dt = datetime.datetime.max
            return (0 if not x.completed else 1, dt)
        self.tasks.sort(key=sort_key)


class TaskWidget(QWidget):
    def __init__(self, task, index, parent=None):
        super().__init__(parent)
        self.task = task
        self.index = index
        self.init_ui()
        self.update_remaining_time()
        # 不再为每个条目单独建定时器，统一由所属 TaskListWidget 每秒刷新

    def init_ui(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(5, 5, 5, 5)

        self.checkbox = QCheckBox()
        self.checkbox.setChecked(self.task.completed)
        self.checkbox.stateChanged.connect(self.on_checkbox_changed)

        main_content = QVBoxLayout()
        main_content.setSpacing(2)

        top_info = QHBoxLayout()
        top_info.setContentsMargins(0, 0, 0, 0)

        note_label = QLabel(self.task.note)
        note_label.setWordWrap(True)

        # 显示循环类型及 day_type
        if self.task.cycle_type != 'none':
            cycle_map = {
                'daily': "每天",
                'weekly': "每周",
                'monthly': "每月",
                'yearly': "每年"
            }
            cycle_text = cycle_map.get(self.task.cycle_type, "")
            if self.task.day_type == 'first':
                cycle_text += "(第一天)"
            elif self.task.day_type == 'last':
                cycle_text += "(最后一天)"
            cycle_label = QLabel(cycle_text)
            cycle_label.setStyleSheet("color: #666; font-size: 10px; margin-left: 5px;")
            top_info.addWidget(note_label)
            top_info.addWidget(cycle_label)
        else:
            top_info.addWidget(note_label)

        bottom_info = QHBoxLayout()
        datetime_label = QLabel(self.task.datetime_str)
        datetime_label.setStyleSheet("color: #666; font-size: 12px;")

        self.remaining_time_label = QLabel("")
        self.remaining_time_label.setStyleSheet("color: #006400; font-size: 12px;")

        if not self.task.completed:
            time_text = format_task_time(self.task)
            if "已到期" in time_text:
                note_label.setStyleSheet("color: red; font-weight: bold;")
                self.remaining_time_label.setStyleSheet("color: red; font-size: 12px;")
            self.remaining_time_label.setText(f"({time_text})")

        bottom_info.addWidget(datetime_label)
        bottom_info.addWidget(self.remaining_time_label)

        main_content.addLayout(top_info)
        main_content.addLayout(bottom_info)

        layout.addWidget(self.checkbox, 0)
        layout.addLayout(main_content, 1)

        self.setLayout(layout)

    def update_remaining_time(self):
        if not self.task.completed:
            time_text = format_task_time(self.task)
            if "已到期" in time_text:
                self.remaining_time_label.setStyleSheet("color: red; font-size: 12px;")
            else:
                self.remaining_time_label.setStyleSheet("color: #006400; font-size: 12px;")
            self.remaining_time_label.setText(f"({time_text})")

    def on_checkbox_changed(self, state):
        self.task.completed = state == Qt.Checked
        if self.parentWidget() and hasattr(self.parentWidget(), 'task_status_changed'):
            self.parentWidget().task_status_changed(self.index, self.task.completed)


class TaskListWidget(QListWidget):
    def __init__(self, task_manager, filter_type, main_window, parent=None):
        super().__init__(parent)
        self.task_manager = task_manager
        self.filter_type = filter_type
        self.main_window = main_window
        self.update_tasks()

        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self.show_context_menu)

        # 一个列表一个定时器，逐条刷新剩余时间，替代每条目一个定时器
        self._refresh_timer = QTimer(self)
        self._refresh_timer.timeout.connect(self.refresh_remaining_times)
        self._refresh_timer.start(1000)

    def refresh_remaining_times(self):
        for i in range(self.count()):
            w = self.itemWidget(self.item(i))
            if w and hasattr(w, 'update_remaining_time'):
                w.update_remaining_time()

    def update_tasks(self):
        self.clear()
        tasks = self.task_manager.get_tasks(self.filter_type)

        if not tasks:
            self.addItem("没有待办事项")
            return

        for i, task in enumerate(tasks):
            item = QListWidgetItem()
            item.setSizeHint(TaskWidget(task, i).sizeHint())
            self.addItem(item)
            self.setItemWidget(item, TaskWidget(task, i, self))

    def task_status_changed(self, index, completed):
        tasks = self.task_manager.get_tasks(self.filter_type)
        if 0 <= index < len(tasks):
            original_index = self.task_manager.tasks.index(tasks[index])
            self.task_manager.toggle_task_status(original_index)
            self.update_tasks()
            if self.filter_type != 'all':
                self.parentWidget().update_all_lists()

    def show_context_menu(self, position):
        index = self.indexAt(position)
        if not index.isValid():
            return

        item = self.itemAt(position)
        if not item:
            return

        widget = self.itemWidget(item)
        if not widget:
            return

        menu = QMenu()
        edit_action = QAction("编辑", self)
        delete_action = QAction("删除", self)

        edit_action.triggered.connect(lambda: self.edit_task(widget.index))
        delete_action.triggered.connect(lambda: self.delete_task(widget.index))

        menu.addAction(edit_action)
        menu.addAction(delete_action)
        menu.exec_(self.mapToGlobal(position))

    def edit_task(self, index):
        tasks = self.task_manager.get_tasks(self.filter_type)
        if 0 <= index < len(tasks):
            original_index = self.task_manager.tasks.index(tasks[index])
            task = tasks[index]

            dialog = QDialog(self)
            dialog.setWindowTitle("编辑待办事项")
            layout = QVBoxLayout(dialog)

            datetime_layout = QHBoxLayout()
            datetime_label = QLabel("待办时间:")
            datetime_edit = QDateTimeEdit()
            datetime_edit.setDisplayFormat("yyyy年MM月dd日HH时mm分")
            try:
                task_datetime = datetime.datetime.strptime(task.datetime_str, "%Y年%m月%d日%H时%M分")
                datetime_edit.setDateTime(QDateTime(task_datetime))
            except Exception as e:
                print(f"解析日期时间出错: {e}")
                datetime_edit.setDateTime(QDateTime.currentDateTime())
            datetime_layout.addWidget(datetime_label)
            datetime_layout.addWidget(datetime_edit)

            note_layout = QHBoxLayout()
            note_label = QLabel("待办备注:")
            note_edit = QLineEdit()
            note_edit.setText(task.note)
            note_layout.addWidget(note_label)
            note_layout.addWidget(note_edit)

            # 循环类型 + 第一天/最后一天下拉
            cycle_layout = QHBoxLayout()
            cycle_label = QLabel("重复类型:")
            cycle_combo = QComboBox()
            cycle_combo.addItems(["不重复", "每天", "每周", "每月", "每年"])

            cycle_mapping = {
                "none": "不重复",
                "daily": "每天",
                "weekly": "每周",
                "monthly": "每月",
                "yearly": "每年"
            }
            current_cycle = cycle_mapping.get(task.cycle_type, "不重复")
            cycle_combo.setCurrentText(current_cycle)

            # 第一天/最后一天下拉
            day_type_label = QLabel("日期选项:")
            day_type_combo = QComboBox()
            day_type_combo.addItems(["第一天", "最后一天"])
            # 根据 task.day_type 设置当前项
            if task.day_type == 'first':
                day_type_combo.setCurrentText("第一天")
            elif task.day_type == 'last':
                day_type_combo.setCurrentText("最后一天")
            else:
                day_type_combo.setCurrentIndex(0)  # 默认第一天，但实际对于非每月/每年会被忽略

            # 联动：仅当 cycle_type 为 每月或每年 时启用 day_type_combo
            def on_cycle_changed():
                is_monthly_or_yearly = cycle_combo.currentText() in ("每月", "每年")
                day_type_combo.setEnabled(is_monthly_or_yearly)
                day_type_label.setEnabled(is_monthly_or_yearly)
                if not is_monthly_or_yearly:
                    day_type_combo.setCurrentIndex(0)  # 重置，但值不会被使用

            cycle_combo.currentTextChanged.connect(on_cycle_changed)
            # 初始设置
            on_cycle_changed()

            cycle_layout.addWidget(cycle_label)
            cycle_layout.addWidget(cycle_combo)
            cycle_layout.addWidget(day_type_label)
            cycle_layout.addWidget(day_type_combo)

            button_layout = QHBoxLayout()
            save_button = QPushButton("保存")
            cancel_button = QPushButton("取消")
            button_layout.addWidget(save_button)
            button_layout.addWidget(cancel_button)

            layout.addLayout(datetime_layout)
            layout.addLayout(note_layout)
            layout.addLayout(cycle_layout)
            layout.addLayout(button_layout)

            save_button.clicked.connect(dialog.accept)
            cancel_button.clicked.connect(dialog.reject)

            if dialog.exec_() == QDialog.Accepted:
                try:
                    new_datetime = datetime_edit.dateTime().toString("yyyy年MM月dd日HH时mm分")
                    new_note = note_edit.text().strip()
                    cycle_type = {
                        "不重复": "none",
                        "每天": "daily",
                        "每周": "weekly",
                        "每月": "monthly",
                        "每年": "yearly"
                    }[cycle_combo.currentText()]

                    # 获取 day_type（仅当 cycle_type 为 monthly/yearly 时有效）
                    day_type = None
                    if cycle_type in ('monthly', 'yearly'):
                        day_type = 'first' if day_type_combo.currentText() == "第一天" else 'last'

                    if not new_note:
                        QMessageBox.warning(dialog, "警告", "待办备注不能为空!")
                        return

                    current_time = datetime.datetime.now().strftime("%Y年%m月%d日%H时%M分")
                    if new_datetime < current_time:
                        QMessageBox.warning(dialog, "警告", "不能设置过去的时间!")
                        return

                    updated_task = Task(
                        new_datetime,
                        new_note,
                        task.completed,
                        cycle_type=cycle_type,
                        day_type=day_type
                    )
                    self.task_manager.update_task(original_index, updated_task)
                    self.update_tasks()
                    self.main_window.statusBar().showMessage(f"已更新待办事项: {new_note}", 3000)
                except Exception as e:
                    QMessageBox.critical(dialog, "错误", f"更新待办事项时出错: {str(e)}")
                    print(f"更新待办事项时出错: {e}")

    def delete_task(self, index):
        tasks = self.task_manager.get_tasks(self.filter_type)
        if 0 <= index < len(tasks):
            original_index = self.task_manager.tasks.index(tasks[index])
            reply = QMessageBox.question(
                self, '确认删除',
                f'确定要删除"{tasks[index].note}"吗?',
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if reply == QMessageBox.Yes:
                try:
                    self.task_manager.delete_task(original_index)
                    self.update_tasks()
                    if self.main_window:
                        self.main_window.statusBar().showMessage("待办事项已删除", 3000)
                except Exception as e:
                    QMessageBox.critical(self, "错误", f"删除待办事项时出错: {str(e)}")
                    print(f"删除待办事项时出错: {e}")


class TaskScheduler:
    def __init__(self, main_window):
        self.main_window = main_window
        self.task_manager = main_window.task_manager
        self.reminder_thread = ReminderThread(self.task_manager)
        self.reminder_thread.reminder_triggered.connect(self.show_reminder)
        self.reminder_thread.expired_tasks_alert.connect(self.show_expired_alert)
        # 不再自动启动，改为显式调用 start_reminder()
        self.active_reminders = {}
        self.temp_tasks = set()

    def start_reminder(self):
        """启动后台提醒线程"""
        self.reminder_thread.start()

    def show_reminder(self, note, datetime_str):
        key = (note, datetime_str)

        reminder = QMessageBox()
        reminder.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.Dialog)

        if key in self.active_reminders:
            try:
                self.active_reminders[key].close()
            except:
                pass
            del self.active_reminders[key]

        if self.main_window.isVisible():
            self.main_window.hide()

        reminder = QMessageBox(self.main_window)
        self.active_reminders[key] = reminder

        reminder.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.Dialog | Qt.CustomizeWindowHint)
        reminder.setWindowTitle("喵来提醒")
        reminder.setText(f"待办事项提醒\n\n{note}\n时间：{datetime_str}")
        reminder.setIcon(QMessageBox.Information)

        later_button = QPushButton(f"稍后提醒({self.reminder_thread.later_time // 60}分钟)")
        later_button.clicked.connect(lambda: self.set_later_reminder(note, datetime_str, reminder))
        ok_button = QPushButton("知道啦")
        ok_button.clicked.connect(lambda: self.handle_reminder_close(note, datetime_str, reminder))

        reminder.addButton(later_button, QMessageBox.ActionRole)
        reminder.addButton(ok_button, QMessageBox.AcceptRole)

        reminder.exec_()

    def handle_reminder_close(self, note, datetime_str, reminder):
        key = (note, datetime_str)
        if key in self.active_reminders:
            del self.active_reminders[key]
        reminder.close()

        for task in self.task_manager.get_tasks('pending'):
            if task.note == note and task.datetime_str == datetime_str:
                if (note, datetime_str) in self.temp_tasks:
                    self.task_manager.delete_task(self.task_manager.tasks.index(task))
                    self.temp_tasks.remove((note, datetime_str))
                else:
                    if task.cycle_type == 'none':
                        index = self.task_manager.tasks.index(task)
                        self.task_manager.toggle_task_status(index)
                    else:
                        # 用“当前时间之后的下一次”推进，避免过期多天时反复弹窗
                        next_time = task.get_next_occurrence(datetime.datetime.now())
                        if next_time:
                            task.datetime_str = next_time.strftime("%Y年%m月%d日%H时%M分")
                            self.task_manager.save_tasks()

                self.main_window.update_all_lists()
                break

        task_id = (datetime_str, note)
        if task_id in self.reminder_thread.triggered_tasks:
            self.reminder_thread.triggered_tasks.remove(task_id)

    def mark_task_as_completed(self, note, datetime_str):
        for task in self.task_manager.get_tasks('pending'):
            if task.note == note and task.datetime_str == datetime_str:
                if task.cycle_type == 'none':
                    index = self.task_manager.tasks.index(task)
                    self.task_manager.toggle_task_status(index)
                else:
                    next_time = task.get_next_occurrence(datetime.datetime.now())
                    if next_time:
                        task.datetime_str = next_time.strftime("%Y年%m月%d日%H时%M分")
                        self.task_manager.save_tasks()

                self.main_window.update_all_lists()
                break

        task_id = (datetime_str, note)
        if task_id in self.reminder_thread.triggered_tasks:
            self.reminder_thread.triggered_tasks.remove(task_id)

    def set_later_reminder(self, note, datetime_str, reminder):
        key = (note, datetime_str)
        if key in self.active_reminders:
            del self.active_reminders[key]
        reminder.close()

        QApplication.processEvents()

        dialog = QInputDialog(self.main_window)
        dialog.setWindowFlags(dialog.windowFlags() | Qt.WindowStaysOnTopHint)
        dialog.setInputMode(QInputDialog.IntInput)
        dialog.setIntMinimum(1)
        dialog.setIntMaximum(1440)
        dialog.setIntValue(self.reminder_thread.later_time // 60)
        dialog.setLabelText("请输入分钟数:")
        dialog.setWindowTitle("设置稍后提醒")

        self.main_window.activateWindow()
        self.main_window.raise_()

        ok = dialog.exec_()
        minutes = dialog.intValue() if ok else None

        if ok and minutes is not None:
            original_task = None
            for task in self.task_manager.get_tasks('pending'):
                if task.note == note and task.datetime_str == datetime_str:
                    original_task = task
                    break

            if original_task:
                new_time = datetime.datetime.now() + datetime.timedelta(minutes=minutes)
                new_datetime_str = new_time.strftime("%Y年%m月%d日%H时%M分")

                temp_task = Task(
                    new_datetime_str,
                    f"{note} (临时提醒)",
                    completed=False,
                    cycle_type='none'
                )
                self.task_manager.add_task(temp_task)
                self.temp_tasks.add((f"{note} (临时提醒)", new_datetime_str))

                if original_task.cycle_type != 'none':
                    next_time = original_task.get_next_occurrence(datetime.datetime.now())
                    if next_time:
                        original_task.datetime_str = next_time.strftime("%Y年%m月%d日%H时%M分")
                        if (datetime_str, note) in self.reminder_thread.triggered_tasks:
                            self.reminder_thread.triggered_tasks.remove((datetime_str, note))
                        self.reminder_thread.triggered_tasks.add((original_task.datetime_str, note))

                self.task_manager.save_tasks()
                self.main_window.update_all_lists()
                self.main_window.statusBar().showMessage(f"已设置稍后提醒: {note}", 3000)

    def show_expired_alert(self, tasks):
        self.reminder_thread.viewed_expired_tasks.extend([task[1] for task in tasks])

        dialog = QDialog(self.main_window)
        dialog.setWindowTitle("过期待办事项提醒")
        layout = QVBoxLayout(dialog)

        text_browser = QTextBrowser()
        text = ""
        for note, time in tasks:
            text += f"• {note} ({time})\n"
        text_browser.setText("以下待办事项已过期：\n" + text)

        ok_button = QPushButton("确定")
        ok_button.clicked.connect(dialog.close)

        layout.addWidget(text_browser)
        layout.addWidget(ok_button)
        dialog.exec_()


class UpdateManager(QObject):
    """版本更新：多镜像并发检查 + 分段下载 + 三重校验 + 安装替换。
    所有信号都发到主线程，UI 用非模态横幅展示，不打断使用。"""
    check_done = pyqtSignal(dict, str)          # (info, source_name) 或 ({}, 原因)
    progress = pyqtSignal(str, int, str)        # (阶段, 百分比, 日志)
    download_done = pyqtSignal(str, str)        # (本地路径, 错误) 错误为空表示成功

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cancel = threading.Event()
        self._check_busy = False
        self._download_busy = False

    def check_update(self):
        """异步入口：把网络检查丢到后台线程，绝不阻塞 GUI 主线程。"""
        if self._check_busy:
            return
        self._check_busy = True
        threading.Thread(target=self._check_update_worker, daemon=True).start()

    def _check_update_worker(self):
        try:
            self._do_check_update()
        finally:
            self._check_busy = False

    def get_update_urls(self):
        override = reg_get(UPDATE_URL_OVERRIDE_VAL, "")
        urls = list(VERSION_URLS)
        if override:
            urls.insert(0, override.rstrip('?') + "?_t=")
        return urls

    def _do_check_update(self):
        stamp = str(int(time.time()))

        def fetch(idx_url):
            idx, url = idx_url
            try:
                opener, _ = make_opener(8)
                req = urllib.request.Request(url + stamp, headers={'User-Agent': 'MiaoReminder-Updater'})
                with opener.open(req, timeout=8) as r:
                    raw = r.read(256 * 1024)
                txt = raw.decode('utf-8', 'ignore').strip()
                if not txt.startswith('{'):
                    return idx, None, "非JSON响应"
                info = json.loads(txt)
                return idx, info, None
            except Exception as e:
                return idx, None, str(e)

        results = []
        with ThreadPoolExecutor(max_workers=max(1, len(self.get_update_urls()))) as ex:
            futures = [ex.submit(fetch, iu) for iu in enumerate(self.get_update_urls())]
            for f in as_completed(futures):
                try:
                    results.append(f.result())
                except Exception:
                    pass

        valid = [(idx, info) for idx, info, err in results if info and info.get('version')]
        if not valid:
            reason = "所有更新源均不可用"
            for idx, info, err in results:
                if err:
                    reason = err
                    break
            self.check_done.emit({}, reason)
            return
        # 按版本号取最高
        valid.sort(key=lambda t: (_version_tuple(t[1].get('version', '')), -t[0]))
        best_idx, best_info = valid[0]
        name = self.get_update_urls()[best_idx].split('/')[2].split('?')[0]
        self.check_done.emit(best_info, name)

    def download(self, info):
        """异步入口：把下载丢到后台线程，绝不阻塞 GUI 主线程。"""
        if self._download_busy:
            return
        self._download_busy = True
        threading.Thread(target=self._download_worker, args=(info,), daemon=True).start()

    def _download_worker(self, info):
        try:
            self._do_download(info)
        finally:
            self._download_busy = False

    def _do_download(self, info):
        self._cancel.clear()
        size = int(info.get('size', 0) or 0)
        expect_sha = (info.get('sha256') or '').strip().lower()
        url_tpl = info.get('download_url') or ''
        candidates = []
        if url_tpl:
            candidates.append(("清单直链", url_tpl))
        candidates.extend(DOWNLOAD_MIRRORS)

        total_bytes = 0
        chunk_size = 512 * 1024
        chunks = []
        os.makedirs(tempfile.gettempdir(), exist_ok=True)
        tmp_path = os.path.join(tempfile.gettempdir(), f"miaoreminder_update_{int(time.time())}.exe")

        # 1 字节 Range 探测，确认镜像可用
        usable = []
        for name, url in candidates:
            try:
                opener, _ = make_opener(12)
                req = urllib.request.Request(url, headers={'Range': 'bytes=0-0', 'User-Agent': 'MiaoReminder-Updater'})
                with opener.open(req, timeout=12) as r:
                    cr = r.headers.get('Content-Range', '')
                    r.read(1)
                if r.status in (200, 206) and (not cr or '/'):
                    usable.append((name, url))
            except Exception:
                continue
        if not usable:
            self.download_done.emit("", "所有下载镜像均不可用，请检查网络")
            return

        if size <= 0:
            self.progress.emit("下载", 0, "清单未提供文件大小，跳过分段，直接下载")
            try:
                opener, _ = make_opener(120)
                with opener.open(urllib.request.Request(usable[0][1], headers={'User-Agent': 'MiaoReminder-Updater'}), timeout=120) as r, open(tmp_path, 'wb') as f:
                    while True:
                        b = r.read(1024 * 256)
                        if not b:
                            break
                        f.write(b)
                self._verify_and_finish(tmp_path, size, expect_sha)
            except Exception as e:
                self.download_done.emit("", f"下载失败: {e}")
            return

        n_chunks = (size + chunk_size - 1) // chunk_size
        for i in range(n_chunks):
            start = i * chunk_size
            end = min(start + chunk_size - 1, size - 1)
            chunks.append({'start': start, 'end': end, 'data': None})

        def get_chunk(chunk, mirror_idx):
            name, url = usable[mirror_idx % len(usable)]
            try:
                opener, _ = make_opener(60)
                req = urllib.request.Request(url, headers={
                    'Range': f'bytes={chunk["start"]}-{chunk["end"]}',
                    'User-Agent': 'MiaoReminder-Updater',
                    'Cache-Control': 'no-cache'})
                with opener.open(req, timeout=60) as r:
                    data = r.read()
                if len(data) != (chunk['end'] - chunk['start'] + 1):
                    return None, f"{name} 返回长度不符"
                return data, None
            except Exception as e:
                return None, str(e)

        def worker(chunk):
            for attempt in range(len(usable) * 2):
                if self._cancel.is_set():
                    return
                data, err = get_chunk(chunk, attempt)
                if data is not None:
                    chunk['data'] = data
                    return
            chunk['error'] = err

        with ThreadPoolExecutor(max_workers=5) as ex:
            futs = [ex.submit(worker, c) for c in chunks]
            done = 0
            for f in as_completed(futs):
                f.result()
                done += 1
                pct = int(done * 100 / n_chunks)
                self.progress.emit("下载", pct, f"已下载 {done}/{n_chunks} 段")

        if self._cancel.is_set():
            self.download_done.emit("", "已取消")
            return
        missing = [c for c in chunks if c.get('data') is None]
        if missing:
            self.download_done.emit("", f"有 {len(missing)} 个分段下载失败，请重试")
            return

        self.progress.emit("校验", 100, "正在合并文件")
        try:
            with open(tmp_path, 'wb') as f:
                for c in chunks:
                    f.write(c['data'])
        except Exception as e:
            self.download_done.emit("", f"写入文件失败: {e}")
            return
        self._verify_and_finish(tmp_path, size, expect_sha)

    def _verify_and_finish(self, tmp_path, size, expect_sha):
        try:
            with open(tmp_path, 'rb') as f:
                head = f.read(2)
                f.seek(0, os.SEEK_END)
                actual_size = f.tell()
            if head != b'MZ':
                self.download_done.emit("", "下载文件不是有效的 Windows 程序")
                return
            if size and actual_size != size:
                self.download_done.emit("", f"文件大小不符（{actual_size} ≠ {size}）")
                return
            if expect_sha:
                h = hashlib.sha256()
                with open(tmp_path, 'rb') as f:
                    for b in iter(lambda: f.read(1024 * 1024), b''):
                        h.update(b)
                if h.hexdigest().lower() != expect_sha:
                    self.download_done.emit("", "SHA256 校验失败，文件可能已损坏")
                    return
            self.download_done.emit(tmp_path, "")
        except Exception as e:
            self.download_done.emit("", f"校验失败: {e}")

    def cancel(self):
        self._cancel.set()


class FloatingWindow(QWidget):
    def __init__(self, task_manager, parent=None):
        super().__init__(parent)
        self.task_manager = task_manager
        self.is_top = True
        self.setWindowTitle("待办事项悬浮窗")
        self.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet("background-color: rgba(255, 255, 255, 220); border-radius: 10px;")
        self.setMinimumSize(300, 200)
        self.init_ui()
        self.update_tasks()

        self.opacity_effect = QGraphicsOpacityEffect()
        self.setGraphicsEffect(self.opacity_effect)
        self.opacity_effect.setOpacity(0.9)
        self._last_signature = None

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_tasks)
        self.timer.start(1000)

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(15, 15, 15, 15)
        layout.setSpacing(10)

        title_layout = QHBoxLayout()
        title_label = QLabel("待办事项")
        title_label.setStyleSheet("font-size: 16px; font-weight: bold;")

        self.top_button = QPushButton("置顶")
        self.top_button.setStyleSheet("""
            QPushButton {
                font-size: 12px;
                border: none;
                background-color: transparent;
                color: #666;
            }
            QPushButton:hover {
                color: #333;
            }
        """)
        self.top_button.clicked.connect(self.toggle_top)

        title_layout.addWidget(title_label)
        title_layout.addStretch()
        title_layout.addWidget(self.top_button)
        layout.addLayout(title_layout)

        self.task_list = QListWidget()
        self.task_list.setStyleSheet("""
            QListWidget {
                background-color: transparent;
                border: none;
                font-size: 14px;
            }
            QListWidget::item {
                padding: 6px;
                border-bottom: 1px solid rgba(0, 0, 0, 10);
            }
        """)
        layout.addWidget(self.task_list)

        close_button = QPushButton("×")
        close_button.setStyleSheet("""
            QPushButton {
                font-size: 20px;
                border: none;
                background-color: transparent;
                color: #666;
            }
            QPushButton:hover {
                color: #333;
            }
        """)
        close_button.clicked.connect(self.hide)
        layout.addWidget(close_button, alignment=Qt.AlignRight)

        self.setMouseTracking(True)

    def toggle_top(self):
        self.is_top = not self.is_top
        if self.is_top:
            self.setWindowFlags(self.windowFlags() | Qt.WindowStaysOnTopHint)
            self.top_button.setText("置顶")
        else:
            self.setWindowFlags(self.windowFlags() & ~Qt.WindowStaysOnTopHint)
            self.top_button.setText("取消置顶")
        self.show()

    def update_tasks(self):
        pending_tasks = self.task_manager.get_tasks('pending')
        # 任务集合签名：仅当“备注+时间+完成状态”变化时重建列表，否则只刷新文字
        signature = tuple((t.note, t.datetime_str, t.completed) for t in pending_tasks)
        if signature != self._last_signature:
            self._last_signature = signature
            self.task_list.clear()
            if not pending_tasks:
                self.task_list.addItem("没有待办事项")
                return
            for task in pending_tasks:
                self.task_list.addItem(f"{task.note} - {format_task_time(task)}")
        else:
            for i, task in enumerate(pending_tasks):
                item = self.task_list.item(i)
                if item:
                    item.setText(f"{task.note} - {format_task_time(task)}")

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.drag_position = event.globalPos() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() == Qt.LeftButton:
            self.move(event.globalPos() - self.drag_position)
            event.accept()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()

        self.task_manager = TaskManager()
        self.ensure_data_directory()

        self.floating_window = None
        self.task_scheduler = TaskScheduler(self)
        self.auto_start_enabled = self.check_auto_start()

        self.init_ui()
        self.init_tray()
        self.sync_auto_start()

        self.is_startup = len(sys.argv) > 1 and sys.argv[1] == "--startup"

        self.setWindowTitle("喵来提醒 - 版权所有 © 爱吃蟹黄先生")
        self.setGeometry(100, 100, 600, 500)

        if self.is_startup:
            self.hide()
            QTimer.singleShot(1000, self.show_startup_notification)
        else:
            self.show()

        icon_path = os.path.abspath("application-note.ico")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))
            self.tray_icon.setIcon(QIcon(icon_path))
        else:
            print(f"警告: 找不到图标文件 {icon_path}")

        # 先处理开机合并提醒，再启动后台线程
        self.handle_startup_reminders()
        self.task_scheduler.start_reminder()

        # 原有的一次性过期检查（已过滤循环任务）
        self.check_expired_tasks_on_start()

        # 版本更新：初始化横幅 + 后台静默检查
        self.update_manager = UpdateManager(self)
        self.update_manager.check_done.connect(self.on_check_done)
        self.update_manager.progress.connect(self.on_update_progress)
        self.update_manager.download_done.connect(self.on_download_done)
        self._init_update_banner()
        self._skipped_version = reg_get("SkippedVersion", "")
        QTimer.singleShot(3000, lambda: self.update_manager.check_update())

    # ---------- 版本更新 UI ----------
    def _init_update_banner(self):
        """非模态横幅：常驻在窗口顶部，显示版本与检查更新，不打断使用。"""
        self.banner = QFrame()
        self.banner.setStyleSheet("QFrame{background:#eef6ff;border:1px solid #c9ddf5;border-radius:6px;}")
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(8, 5, 8, 5)
        self.banner_label = QLabel(f"当前版本 v{APP_VERSION}")
        self.banner_label.setStyleSheet("color:#333;font-size:12px;")
        self.banner_btn = QPushButton("检查更新")
        self.banner_btn.setFixedWidth(80)
        self.banner_btn.clicked.connect(self.manual_check_update)
        self.update_status_label = QLabel("")
        self.update_status_label.setStyleSheet("color:#666;font-size:11px;")
        bl.addWidget(self.banner_label)
        bl.addWidget(self.update_status_label, 1)
        bl.addWidget(self.banner_btn)
        self._main_layout.insertWidget(0, self.banner)
        self.banner.hide()

    def manual_check_update(self):
        self.banner.show()
        self.banner_btn.setEnabled(False)
        self.update_status_label.setText("正在检查更新…")
        self.update_manager.check_update()

    def on_check_done(self, info, source):
        self.banner.show()
        self.banner_btn.setEnabled(True)
        if not info:
            self.update_status_label.setText(f"检查失败：{source}")
            return
        online = info.get('version', '')
        self.update_status_label.setText(f"线上 v{online} · 来源 {source}")
        if _version_tuple(online) > _version_tuple(APP_VERSION):
            if online == self._skipped_version:
                self.update_status_label.setText(f"发现新版本 v{online}（已跳过）")
                return
            notes = info.get('notes', '')
            detail = f"发现新版本 v{online}\n\n{notes}\n\n是否现在更新？"
            msg = QMessageBox(self)
            msg.setWindowTitle("发现新版本")
            msg.setText(detail)
            msg.setIcon(QMessageBox.Information)
            upd = msg.addButton("立即更新", QMessageBox.AcceptRole)
            skip = msg.addButton("跳过此版本", QMessageBox.ActionRole)
            later = msg.addButton("稍后再说", QMessageBox.RejectRole)
            msg.exec_()
            clicked = msg.clickedButton()
            if clicked == upd:
                self.banner_btn.setEnabled(False)
                self.update_status_label.setText("准备下载…")
                self.update_manager.download(info)
            elif clicked == skip:
                self._skipped_version = online
                reg_set("SkippedVersion", online)
        else:
            self.update_status_label.setText(f"已是最新版本 · 来源 {source}")

    def on_update_progress(self, stage, pct, log):
        self.update_status_label.setText(f"{stage} {pct}% · {log}")

    def on_download_done(self, path, error):
        self.banner_btn.setEnabled(True)
        if error:
            self.update_status_label.setText(f"更新失败：{error}")
            QMessageBox.warning(self, "更新失败", error + "\n\n请稍后重试，或检查网络。")
            return
        self.update_status_label.setText("下载完成，正在安装…")
        ok = self._install_update(path)
        if not ok:
            QMessageBox.warning(self, "安装失败", "新版本安装失败，当前版本仍可正常使用。")
            return
        reply = QMessageBox.question(self, "更新完成", "新版本已安装完成，是否立即重启？\n（选择稍后，下次打开即为新版）",
                                     QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        if reply == QMessageBox.Yes:
            self.restart_app()

    def _install_update(self, new_exe_path):
        """Windows 允许重命名正在运行的 exe：旧的改 .bak，新的写到位。"""
        if getattr(sys, 'frozen', False):
            target = sys.executable
        else:
            self.update_status_label.setText("开发模式不替换 exe")
            return False
        try:
            with open(new_exe_path, 'rb') as f:
                if f.read(2) != b'MZ':
                    return False
            new_size = os.path.getsize(new_exe_path)
            bak = target + ".bak"
            if os.path.exists(bak):
                try:
                    os.remove(bak)
                except Exception:
                    pass
            os.rename(target, bak)          # 重命名运行中的 exe
            shutil.copy2(new_exe_path, target)
            if os.path.getsize(target) != new_size:
                os.rename(bak, target)      # 还原
                return False
            # 邻目录再放一份，便于双击
            side = os.path.join(os.path.dirname(target),
                                f"喵来提醒_新版_{int(time.time())}.exe")
            try:
                shutil.copy2(new_exe_path, side)
            except Exception:
                pass
            try:
                os.remove(new_exe_path)
            except Exception:
                pass
            return True
        except Exception as e:
            print(f"安装更新失败: {e}")
            return False

    def restart_app(self):
        """PyInstaller 单文件重启：清理 _MEI 环境变量，否则新实例复用旧目录会崩。"""
        for k in ('_MEIPASS2', '_PYI_APPLICATION_HOME_DIR', '_PYI_ARCHIVE_FILE'):
            os.environ.pop(k, None)
        os.environ['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
        python = sys.executable
        self.task_scheduler.reminder_thread.running = False
        self.tray_icon.hide()
        QCoreApplication.quit()
        def _force_exit():
            os._exit(0)
        QTimer.singleShot(3000, _force_exit)
        try:
            subprocess.Popen([python], close_fds=True)
        except Exception as e:
            print(f"拉起新实例失败: {e}")
        # 3 秒兜底强杀本进程
        threading.Timer(3.2, os._exit, args=(0,)).start()

    def show_startup_notification(self):
        self.tray_icon.showMessage(
            "喵来提醒",
            "程序已在后台运行",
            QSystemTrayIcon.Information,
            3000
        )

    def ensure_data_directory(self):
        data_dir = os.path.dirname(self.task_manager.file_path)
        if not os.path.exists(data_dir):
            try:
                os.makedirs(data_dir)
                print(f"创建数据目录: {data_dir}")
            except Exception as e:
                print(f"创建数据目录失败: {e}")

    def init_tray(self):
        icon_path = os.path.abspath("application-note.ico")
        if os.path.exists(icon_path):
            try:
                self.tray_icon = QSystemTrayIcon(QIcon(icon_path), self)
            except Exception as e:
                print(f"加载自定义图标出错: {e}")
                self.tray_icon = QSystemTrayIcon(self.style().standardIcon(QStyle.SP_ComputerIcon))
        else:
            self.tray_icon = QSystemTrayIcon(self.style().standardIcon(QStyle.SP_ComputerIcon))

        self.tray_icon.setToolTip("喵来提醒")
        self.tray_icon.activated.connect(self.on_tray_activated)

        tray_menu = QMenu()
        show_action = QAction("显示主窗口", self)
        quit_action = QAction("退出", self)
        settings_action = QAction("设置稍后提醒时间", self)

        show_action.triggered.connect(self.show_main_window)
        quit_action.triggered.connect(self.quit_app)
        settings_action.triggered.connect(self.settings_later_time)

        tray_menu.addAction(show_action)
        tray_menu.addAction(settings_action)
        tray_menu.addSeparator()
        tray_menu.addAction(quit_action)

        self.tray_icon.setContextMenu(tray_menu)

        QTimer.singleShot(1000, self.tray_icon.show)

    def show_main_window(self):
        self.showNormal()
        self.activateWindow()
        self.raise_()

    def on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.DoubleClick:
            self.showNormal()

    def settings_later_time(self):
        minutes, ok = QInputDialog.getInt(self, "默认稍后提醒",
                                          "请设置默认稍后提醒分钟数:",
                                          self.task_scheduler.reminder_thread.later_time // 60, 1, 1440)
        if ok:
            self.task_scheduler.reminder_thread.set_later_time(minutes)

    def quit_app(self):
        self.task_scheduler.reminder_thread.running = False
        self.task_scheduler.reminder_thread.wait()
        self.tray_icon.hide()
        QCoreApplication.quit()

    def check_expired_tasks_on_start(self):
        current_time = datetime.datetime.now()
        expired_tasks = []
        for task in self.task_manager.get_tasks('pending'):
            if task.cycle_type != 'none':  # 循环任务由合并逻辑处理
                continue
            try:
                task_time = datetime.datetime.strptime(task.datetime_str, "%Y年%m月%d日%H时%M分")
                if task_time < current_time:
                    expired_tasks.append((task.note, task.datetime_str))
            except Exception as e:
                print(f"解析任务时间出错: {e}")
        if expired_tasks:
            self.task_scheduler.show_expired_alert(expired_tasks)

    def create_menu_bar(self):
        menubar = self.menuBar()
        settings_menu = menubar.addMenu("设置")

        self.auto_start_action = QAction("开机自启动", self, checkable=True)
        self.auto_start_action.setChecked(self.auto_start_enabled)
        self.auto_start_action.triggered.connect(self.toggle_auto_start)
        settings_menu.addAction(self.auto_start_action)

        settings_menu.addSeparator()
        settings_later_action = QAction("设置默认稍后提醒时间", self)
        settings_later_action.triggered.connect(self.settings_later_time)
        settings_menu.addAction(settings_later_action)
        dnd_action = QAction("夜间免打扰设置", self)
        dnd_action.triggered.connect(self.settings_dnd)
        settings_menu.addAction(dnd_action)
        check_update_action = QAction("检查更新", self)
        check_update_action.triggered.connect(self.manual_check_update)
        settings_menu.addAction(check_update_action)

    def settings_dnd(self):
        """设置免打扰时段：时段内到期提醒延后到时段结束再弹。"""
        enabled, start, end = get_dnd_config()
        dialog = QDialog(self)
        dialog.setWindowTitle("夜间免打扰设置")
        layout = QVBoxLayout(dialog)
        cb = QCheckBox("启用免打扰（时段内不弹窗，结束后补提醒）")
        cb.setChecked(enabled)
        layout.addWidget(cb)

        row = QHBoxLayout()
        start_edit = QDateTimeEdit()
        start_edit.setDisplayFormat("HH时")
        start_edit.setDateTime(QDateTime.currentDateTime().setHms(start, 0, 0))
        end_edit = QDateTimeEdit()
        end_edit.setDisplayFormat("HH时")
        end_edit.setDateTime(QDateTime.currentDateTime().setHms(end, 0, 0))
        row.addWidget(QLabel("开始:"))
        row.addWidget(start_edit)
        row.addWidget(QLabel("结束:"))
        row.addWidget(end_edit)
        layout.addLayout(row)

        hint = QLabel("例如 22时 到 8时：夜间到期的提醒会延后到早上 8 点统一弹出。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#666;")
        layout.addWidget(hint)

        buttons = QHBoxLayout()
        ok = QPushButton("保存")
        cancel = QPushButton("取消")
        buttons.addWidget(ok)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)
        ok.clicked.connect(dialog.accept)
        cancel.clicked.connect(dialog.reject)

        if dialog.exec_() == QDialog.Accepted:
            reg_set(DND_ENABLED_VAL, int(cb.isChecked()), winreg.REG_DWORD)
            reg_set(DND_START_VAL, start_edit.time().hour(), winreg.REG_DWORD)
            reg_set(DND_END_VAL, end_edit.time().hour(), winreg.REG_DWORD)
            self.statusBar().showMessage("免打扰设置已保存", 3000)

    def init_ui(self):
        central_widget = QWidget()
        self.setCentralWidget(central_widget)

        main_layout = QVBoxLayout(central_widget)
        self._main_layout = main_layout

        self.create_menu_bar()

        # 时间输入部分
        time_input_widget = QWidget()
        time_layout = QHBoxLayout(time_input_widget)
        time_layout.setContentsMargins(0, 0, 0, 0)

        datetime_label = QLabel("待办时间:")
        self.datetime_edit = QDateTimeEdit()
        self.datetime_edit.setDisplayFormat("yyyy年MM月dd日HH时mm分")
        self.datetime_edit.setDateTime(QDateTime.currentDateTime())
        self.current_time_button = QPushButton("获取当前时间")
        self.current_time_button.clicked.connect(self.set_current_time)

        # 悬浮窗按钮
        self.floating_button = QPushButton("显示悬浮窗")
        self.floating_button.clicked.connect(self.toggle_floating_window)
        self.floating_button.setStyleSheet("""
            QPushButton {
                background-color: #f0f0f0;
                border: 1px solid #ccc;
                padding: 5px;
            }
        """)

        time_layout.addWidget(datetime_label)
        time_layout.addWidget(self.datetime_edit, 1)
        time_layout.addWidget(self.current_time_button)
        time_layout.addWidget(self.floating_button)

        # 备注与添加部分（包含重复类型和第一天/最后一天）
        note_input_widget = QWidget()
        note_layout = QHBoxLayout(note_input_widget)
        note_layout.setContentsMargins(0, 0, 0, 0)

        note_label = QLabel("待办备注:")
        self.note_edit = QLineEdit()

        add_button = QPushButton("添加")
        add_button.clicked.connect(self.add_task)

        cycle_label = QLabel("重复类型:")
        self.cycle_combo = QComboBox()
        self.cycle_combo.addItems(["不重复", "每天", "每周", "每月", "每年"])

        # 新增：第一天/最后一天下拉
        day_type_label = QLabel("日期选项:")
        self.day_type_combo = QComboBox()
        self.day_type_combo.addItems(["第一天", "最后一天"])
        # 仅当月/年时启用
        self.day_type_combo.setEnabled(False)
        day_type_label.setEnabled(False)

        # 联动：切换重复类型时启用/禁用 day_type_combo
        def on_cycle_changed(text):
            is_monthly_or_yearly = text in ("每月", "每年")
            self.day_type_combo.setEnabled(is_monthly_or_yearly)
            day_type_label.setEnabled(is_monthly_or_yearly)
            if not is_monthly_or_yearly:
                self.day_type_combo.setCurrentIndex(0)  # 重置，但值不会被使用

        self.cycle_combo.currentTextChanged.connect(on_cycle_changed)

        note_layout.addWidget(note_label)
        note_layout.addWidget(self.note_edit, 1)
        note_layout.addWidget(cycle_label)
        note_layout.addWidget(self.cycle_combo)
        note_layout.addWidget(day_type_label)
        note_layout.addWidget(self.day_type_combo)
        note_layout.addWidget(add_button)

        # 任务标签页
        self.tab_widget = QTabWidget()
        self.tab_widget.setTabPosition(QTabWidget.West)

        self.pending_list = TaskListWidget(self.task_manager, 'pending', self)
        self.completed_list = TaskListWidget(self.task_manager, 'completed', self)
        self.all_list = TaskListWidget(self.task_manager, 'all', self)

        self.tab_widget.addTab(self.pending_list, "待处理")
        self.tab_widget.addTab(self.completed_list, "已完成")
        self.tab_widget.addTab(self.all_list, "全部事项")

        self.tab_widget.currentChanged.connect(self.tab_changed)

        main_layout.addWidget(time_input_widget)
        main_layout.addWidget(note_input_widget)
        main_layout.addWidget(self.tab_widget, 1)

        self.statusBar().showMessage("就绪")

    def toggle_auto_start(self, checked):
        self.auto_start_enabled = checked
        if checked:
            self.add_to_startup()
        else:
            self.remove_from_startup()
        self.save_auto_start_setting(checked)

    def _is_in_startup(self):
        """真实读取开机自启注册表项是否存在。"""
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                 r"Software\Microsoft\Windows\CurrentVersion\Run",
                                 0, winreg.KEY_READ)
            value, _ = winreg.QueryValueEx(key, "MiaoReminder")
            winreg.CloseKey(key)
            return bool(value)
        except WindowsError:
            return False

    def check_auto_start(self):
        """返回用户意图：优先真实自启项，其次用户设置，默认开启。
        注意：这里绝不写“假勾选”，真正写入在 init_ui 之后的 sync_auto_start 完成。"""
        if self._is_in_startup():
            return True
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, UPDATE_SETTINGS_KEY, 0, winreg.KEY_READ)
            value, _ = winreg.QueryValueEx(key, "AutoStart")
            winreg.CloseKey(key)
            return bool(value)
        except WindowsError:
            return True

    def sync_auto_start(self):
        """让真实注册表状态追上用户意图，修复“显示勾选但没自启”的问题。"""
        if self.auto_start_enabled and not self._is_in_startup():
            try:
                self.add_to_startup()
            except Exception as e:
                print(f"默认启用开机自启失败: {e}")

    def save_auto_start_setting(self, enabled):
        try:
            key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\MiaoReminder\Settings")
            winreg.SetValueEx(key, "AutoStart", 0, winreg.REG_DWORD, int(enabled))
            winreg.CloseKey(key)
        except WindowsError as e:
            print(f"保存开机自启动设置失败: {e}")

    def add_to_startup(self):
        try:
            if getattr(sys, 'frozen', False):
                exe_path = sys.executable
            else:
                exe_path = os.path.abspath(sys.argv[0])

            try:
                buf = ctypes.create_unicode_buffer(260)
                ctypes.windll.kernel32.GetShortPathNameW(exe_path, buf, 260)
                exe_path = buf.value
            except:
                pass

            startup_cmd = f'"{exe_path}" --startup'

            with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Run",
                    0,
                    winreg.KEY_ALL_ACCESS
            ) as key:
                winreg.SetValueEx(key, "MiaoReminder", 0, winreg.REG_SZ, startup_cmd)

            self.auto_start_action.setChecked(True)
            self.statusBar().showMessage("已设置开机自启动", 3000)
        except Exception as e:
            QMessageBox.warning(self, "警告", f"设置开机自启动失败: {str(e)}")
            print(f"设置开机自启动失败: {str(e)}")

    def remove_from_startup(self):
        try:
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                0,
                winreg.KEY_WRITE
            )
            try:
                winreg.DeleteValue(key, "MiaoReminder")
                self.auto_start_action.setChecked(False)
                self.statusBar().showMessage("已取消开机自启动", 3000)
            except WindowsError as e:
                if e.winerror == 2:
                    self.auto_start_action.setChecked(False)
                    self.statusBar().showMessage("开机自启动未设置", 3000)
                else:
                    raise e
            finally:
                winreg.CloseKey(key)
        except WindowsError as e:
            QMessageBox.warning(self, "警告", f"取消开机自启动失败: {str(e)}")

    def toggle_floating_window(self):
        if self.floating_window and self.floating_window.isVisible():
            self.floating_window.hide()
        else:
            if not self.floating_window:
                self.floating_window = FloatingWindow(self.task_manager)
                screen_geometry = QApplication.desktop().availableGeometry()
                x = screen_geometry.width() - self.floating_window.width() - 20
                y = screen_geometry.height() - self.floating_window.height() - 20
                self.floating_window.move(x, y)
            self.floating_window.show()

    def set_current_time(self):
        current_time = QDateTime.currentDateTime()
        self.datetime_edit.setDateTime(current_time)

    def add_task(self):
        datetime_str = self.datetime_edit.dateTime().toString("yyyy年MM月dd日HH时mm分")
        note = self.note_edit.text().strip()

        # 智能解析：备注里写了“明天下午3点开会”这类中文时间时，自动识别并写入时间
        natural_time, natural_note = parse_natural_datetime(note)
        if natural_time:
            now_str = datetime.datetime.now().strftime(DT_FMT)
            if natural_time >= now_str:
                datetime_str = natural_time
                note = natural_note or note
                self.statusBar().showMessage(f"已识别时间：{datetime_str}", 4000)

        cycle_type = {
            "不重复": "none",
            "每天": "daily",
            "每周": "weekly",
            "每月": "monthly",
            "每年": "yearly"
        }[self.cycle_combo.currentText()]

        # 获取 day_type（仅当 cycle_type 为 monthly/yearly 时有效）
        day_type = None
        if cycle_type in ('monthly', 'yearly'):
            day_type = 'first' if self.day_type_combo.currentText() == "第一天" else 'last'

        if not note:
            QMessageBox.warning(self, "警告", "待办备注不能为空!")
            return

        current_time = datetime.datetime.now().strftime("%Y年%m月%d日%H时%M分")
        if datetime_str < current_time:
            QMessageBox.warning(self, "警告", "不能设置过去的时间!")
            return

        task = Task(datetime_str, note, cycle_type=cycle_type, day_type=day_type)
        self.task_manager.add_task(task)

        self.note_edit.clear()
        self.datetime_edit.setDateTime(QDateTime.currentDateTime())
        self.cycle_combo.setCurrentText("不重复")
        self.day_type_combo.setCurrentIndex(0)      # 重置为第一天

        self.update_all_lists()
        self.statusBar().showMessage(f"已添加待办事项: {note}", 3000)

    def tab_changed(self, index):
        self.update_all_lists()

    def update_all_lists(self):
        self.task_manager.sort_tasks()
        self.pending_list.update_tasks()
        self.completed_list.update_tasks()
        self.all_list.update_tasks()
        QApplication.processEvents()

    def closeEvent(self, event):
        if self.tray_icon.isVisible():
            self.hide()
            event.ignore()
        else:
            self.task_scheduler.reminder_thread.running = False
            self.task_scheduler.reminder_thread.quit()
            self.task_scheduler.reminder_thread.wait(1000)
            super().closeEvent(event)

    def handle_startup_reminders(self):
        """开机时处理所有过期的循环任务，合并提醒并更新下次时间"""
        current_time = datetime.datetime.now()
        expired_recurring = []
        for task in self.task_manager.get_tasks('pending'):
            if task.cycle_type != 'none':
                try:
                    task_time = datetime.datetime.strptime(task.datetime_str, "%Y年%m月%d日%H时%M分")
                    if task_time < current_time:
                        expired_recurring.append(task)
                except:
                    pass

        if not expired_recurring:
            return

        # 按 note 分组
        groups = {}
        for task in expired_recurring:
            groups.setdefault(task.note, []).append(task)

        # 准备汇总信息
        summary_lines = []
        for note, tasks in groups.items():
            expired_times = [t.datetime_str for t in tasks]
            # 更新每个任务至下一次发生时间
            for t in tasks:
                new_time = t.get_next_occurrence(current_time)
                if new_time:
                    t.datetime_str = new_time.strftime("%Y年%m月%d日%H时%M分")
            # 加入汇总
            summary_lines.append(f"• {note}：")
            summary_lines.extend(f"  {t}" for t in expired_times)

        self.task_manager.save_tasks()
        self.update_all_lists()

        # 显示合并提醒对话框
        if summary_lines:
            self.show_merged_reminder_dialog("\n".join(summary_lines))

    def show_merged_reminder_dialog(self, detail_text):
        """显示合并提醒对话框"""
        dialog = QDialog(self)
        dialog.setWindowTitle("喵来提醒 - 重复事项汇总")
        dialog.setWindowFlags(dialog.windowFlags() | Qt.WindowStaysOnTopHint)
        layout = QVBoxLayout(dialog)

        label = QLabel("以下重复事项在您关机期间多次到期，已自动更新为下一次提醒时间：")
        label.setWordWrap(True)
        layout.addWidget(label)

        text_browser = QTextBrowser()
        text_browser.setText(detail_text)
        layout.addWidget(text_browser)

        ok_button = QPushButton("确定")
        ok_button.clicked.connect(dialog.accept)
        layout.addWidget(ok_button)

        dialog.exec_()

if __name__ == "__main__":
    # 设置应用程序信息
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(u'MiaoReminder.App')

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("喵来提醒")
    app.setApplicationDisplayName("喵来提醒")
    app.setWindowIcon(QIcon("application-note.ico"))

    font = QFont("Microsoft YaHei", 9)
    app.setFont(font)

    # 确保只运行一个实例
    mutex_id = '喵来提醒_9f5b5d5c-7d7a-4dca-9b6a-8c15b4f3d9a1'
    mutex = ctypes.windll.kernel32.CreateMutexW(None, False, mutex_id)
    if mutex:
        last_error = ctypes.windll.kernel32.GetLastError()
        if last_error == 183:
            try:
                QMessageBox.information(None, "提示", "喵来提醒已经在运行中")
            except:
                pass
            sys.exit(0)

    app.setStyle('Fusion')

    window = MainWindow()
    sys.exit(app.exec_())