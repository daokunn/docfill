"""
文件输出 & 日志模块
职责：
  1. 管理输出根目录（与模板物理隔离）
  2. 生成业务输出子文件夹：业务名_客户名_年月
  3. 还原模板内部目录结构
  4. 重名策略：追加序号_身份证后四位 / 覆盖 / 跳过
  5. 输出形态：auto（单模板出文件/多模板出文件夹）/ flat（只出文件）/ folder（出文件夹）
  6. 定制文件命名：{{姓名}}-{{公司名}}，走 core.expression 引擎，全局默认+业务覆盖
  7. 操作日志：写入程序目录 logs/（不再污染输出目录），带自动清理
不处理模板内容、不处理 UI。
"""

import datetime
import glob
import logging
import os
import re
from typing import Dict, Optional

from config.settings import get_settings
from app_paths import APP_DIR, is_subpath
from core.filename_builder import render_filename


class OutputError(Exception):
    """输出模块错误"""
    pass


class OutputManager:
    """文件输出管理器"""

    def __init__(self):
        """文件输出管理器"""
        self.settings = get_settings()            # 全局配置实例
        self._logger: Optional[logging.Logger] = None  # 操作日志 logger（延迟创建）
        self._batch_id: str = ""                  # 本批次标识，日志按批分文件
        self._reserved_paths: set = set()         # 本批次已分配的输出路径（渲染前防覆盖）

    @property
    def output_root(self) -> str:
        """输出根目录路径"""
        return self.settings.output_root_dir

    def ensure_output_root(self) -> str:
        """确保输出根目录存在，返回路径。不存在则创建，无权限则抛错。"""
        root = self.output_root
        if not root:
            raise OutputError("未设置输出目录，请先在设置中配置输出路径")
        template_root = self.settings.template_root_dir
        if template_root and is_subpath(root, template_root):
            raise OutputError(
                f"输出目录不能放在模板目录内：{root}\n请选择模板目录之外的文件夹。")
        try:
            if not os.path.exists(root):
                os.makedirs(root, exist_ok=True)
            # 用唯一临时文件做写权限探测：网页版可能并发生成，
            # 固定文件名 .write_test 会互相删除导致误报“目录创建失败”。
            import tempfile
            fd, probe = tempfile.mkstemp(prefix=".write_test_", dir=root)
            os.close(fd)
            os.remove(probe)
        except PermissionError:
            raise OutputError(f"输出目录无写入权限：{root}")
        except OSError as e:
            raise OutputError(f"输出目录创建失败：{e}")
        return root

    def resolve_customer_name(self, variables: Dict[str, str]) -> str:
        """按优先级找出客户名变量，找不到返回空字符串。"""
        preferred = str(self.settings.get("customer_var", "") or "").strip()
        candidates = [preferred, "客户名", "姓名", "单位", "公司", "客户"]

        seen = set()
        for name in candidates:
            if not name or name in seen:
                continue
            seen.add(name)
            value = str(variables.get(name, "") or "").strip()
            if value:
                return value

        for name, value in variables.items():
            if not str(value or "").strip():
                continue
            if "客户" in name or "姓名" in name:
                return str(value).strip()
        return ""

    def has_customer_name(self, variables: Dict[str, str]) -> bool:
        """是否能为输出目录找到客户名。"""
        return bool(self.resolve_customer_name(variables))

    def build_subfolder_name(self, business_name: str, variables: Dict[str, str]) -> str:
        """生成业务输出子文件夹名称：业务名_客户名_年月。"""
        customer_name = self.resolve_customer_name(variables) or "未知客户"
        customer_name = _sanitize_filename(customer_name)
        year_month = datetime.date.today().strftime("%Y%m")
        return f"{business_name}_{customer_name}_{year_month}"

    def get_output_dir(self, business_name: str, variables: Dict[str, str],
                       flat: bool = False) -> str:
        """获取（并创建）业务输出目录。flat=True 时直接返回输出根目录。"""
        root = self.ensure_output_root()
        if flat:
            return root
        output_dir = os.path.join(root, self.build_subfolder_name(business_name, variables))
        os.makedirs(output_dir, exist_ok=True)
        return output_dir

    def effective_output_mode(self, business_name: str, template_count: int) -> str:
        """解析最终输出形态：auto 时单模板=flat、多模板=folder。"""
        mode = self.settings.output_mode(business_name)
        if mode in ("flat", "folder"):
            return mode
        return "flat" if template_count <= 1 else "folder"

    def resolve_output_path(self, template_rel_path: str, output_dir: str,
                            variables: Dict[str, str], business_name: str = "",
                            name_template: str = "") -> str:
        """还原目录结构、应用定制命名与重名策略，返回最终输出路径。

        :param template_rel_path: 模板相对路径
        :param output_dir: 业务输出目录（flat 模式即输出根目录）
        :param variables: 变量字典
        :param business_name: 业务名（供 {{业务名}} 与业务级命名覆盖）
        :param name_template: 调用方显式模板；空则取配置（业务覆盖/全局）
        :return: 最终路径；空串表示按“跳过”策略跳过
        """
        rel_dir = os.path.dirname(template_rel_path)
        target_dir = os.path.join(output_dir, rel_dir) if rel_dir else output_dir
        os.makedirs(target_dir, exist_ok=True)

        tpl = name_template if name_template else self.settings.filename_template(business_name)
        customer_name = self.resolve_customer_name(variables)
        filename = render_filename(
            tpl, variables,
            business_name=business_name,
            template_rel_path=template_rel_path,
            customer_name=customer_name,
        )
        target_path = os.path.join(target_dir, filename)

        strategy = self.settings.rename_strategy
        if strategy == "overwrite":
            self._reserved_paths.add(target_path)
            return target_path
        if strategy == "skip":
            if os.path.exists(target_path) or target_path in self._reserved_paths:
                return ""
            self._reserved_paths.add(target_path)
            return target_path
        path = self._apply_append_seq(target_path, variables)
        self._reserved_paths.add(path)
        return path

    def _apply_append_seq(self, target_path: str, variables: Dict[str, str]) -> str:
        """重名时追加 _序号_身份证后四位（同时考虑本批次已占用路径）。"""
        if not os.path.exists(target_path) and target_path not in self._reserved_paths:
            return target_path

        id_card_var = self.settings.get("id_card_var", "身份证号")
        id_card = str(variables.get(id_card_var, "")).strip()
        id_suffix = id_card[-4:] if len(id_card) >= 4 else ""

        stem, ext = os.path.splitext(os.path.basename(target_path))
        dir_name = os.path.dirname(target_path)

        seq = 1
        while True:
            name = f"{stem}_{seq}_{id_suffix}{ext}" if id_suffix else f"{stem}_{seq}{ext}"
            path = os.path.join(dir_name, name)
            if not os.path.exists(path) and path not in self._reserved_paths:
                return path
            seq += 1

    # ---- 操作日志：写入程序目录 logs/，按批次一个文件，带清理 ----
    def _log_directory(self) -> str:
        configured = str(self.settings.get("log_dir", "") or "").strip()
        log_dir = configured or os.path.join(APP_DIR, "logs")
        os.makedirs(log_dir, exist_ok=True)
        return log_dir

    @property
    def log_path(self) -> str:
        """本批次日志文件路径（未开始批次时给占位名）。"""
        batch = self._batch_id or datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        return os.path.join(self._log_directory(), f"生成日志_{batch}.log")

    def start_batch(self, business_name: str = "") -> str:
        """开始一个日志批次：生成批次号并重置 logger，返回日志文件路径。"""
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        safe = _sanitize_filename(business_name or "业务")
        self._batch_id = f"{stamp}_{safe}"[:80]
        self._reserved_paths = set()  # 新批次重置已占用路径
        self.reset_logger()
        return self.log_path

    def get_logger(self, output_dir: str = "") -> logging.Logger:
        """获取操作日志 logger，写入程序目录 logs/（与输出目录无关）。"""
        if self._logger is not None:
            return self._logger
        if not self._batch_id:
            self.start_batch("")
        log_path = self.log_path
        logger = logging.getLogger("doc_filler")
        logger.setLevel(logging.INFO)
        fh = logging.FileHandler(log_path, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(fh)
        self._logger = logger
        logger.info(f"===== 生成日志 {self._batch_id} =====")
        return logger

    def reset_logger(self) -> None:
        """重置 logger（切换批次时调用）。"""
        if self._logger is not None:
            for handler in list(self._logger.handlers):
                handler.close()
                self._logger.removeHandler(handler)
            self._logger = None

    def cleanup_logs(self) -> int:
        """按保留天数/份数清理旧日志，返回删除份数。"""
        try:
            keep_days = int(self.settings.get("log_keep_days", 30) or 30)
            keep_count = int(self.settings.get("log_keep_count", 50) or 50)
        except (TypeError, ValueError):
            keep_days, keep_count = 30, 50

        log_dir = self._log_directory()
        files = [p for p in glob.glob(os.path.join(log_dir, "生成日志_*.log"))
                 if os.path.isfile(p)]
        files.sort(key=lambda p: os.path.getmtime(p), reverse=True)

        removed = 0
        now_ts = datetime.datetime.now().timestamp()
        for index, path in enumerate(files):
            try:
                too_old = keep_days >= 0 and (now_ts - os.path.getmtime(path)) > keep_days * 86400
                too_many = keep_count >= 0 and index >= keep_count
            except OSError:
                continue
            if too_old or too_many:
                try:
                    os.remove(path)
                    removed += 1
                except OSError:
                    pass
        return removed


def _sanitize_filename(name: str) -> str:
    """清理文件名非法字符。"""
    return re.sub(r'[\\/:*?"<>|]', "_", str(name or "")).strip()
