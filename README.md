<div align="center">

<img src="docs/screenshots/main-window.png" alt="DocFill 主界面" width="820" />

<h1>DocFill</h1>

<p><b>把一段客户资料，变成一整套填好的 Word / Excel 文档。</b></p>

<p>
  <img src="https://img.shields.io/badge/version-v1.2.1-16A34A" alt="v1.2.1" />
  <img src="https://img.shields.io/badge/Windows-0078D4?logo=windows&logoColor=white" alt="Windows" />
  <img src="https://img.shields.io/badge/信创Linux_·_麒麟_·_ARM-EE3124?logo=linux&logoColor=white" alt="Linux" />
  <img src="https://img.shields.io/badge/离线-100%25-16A34A" alt="离线" />
  <img src="https://img.shields.io/badge/License-MIT-yellow" alt="MIT" />
</p>

</div>

---

## 我该用哪个版本？

| 你的情况 | 选这个 | 怎么开始 |
| --- | --- | --- |
| **Windows 办公机**，不想碰 Python | 桌面版 | 下载 `DocFill-v1.2.1.exe` → 双击。想启动更快可下 `DocFill-v1.2.1-portable.zip` |
| **信创 Linux / 麒麟 / ARM / Mac**，或习惯用浏览器 | 网页版 | 下载 `DocFill-v1.2.1-web.zip` 解压 → `python start.py`（要 Python 3.8+） |
| **想改代码** | 源码 | `git clone` 后按下面步骤跑 |

全部下载在 **[Releases](https://github.com/daokunn/docfill/releases/latest)**。

> 桌面版和网页版是**同一套核心代码**，只是界面不同：桌面版用窗口，网页版用浏览器。
> 网页版不再提供 exe —— exe 只能在 Windows x86 上跑，麒麟 ARM 用不了，所以改成纯源码，任何架构都能跑。

---

## 它替你省掉什么

| 没有它 | 有了它 |
| --- | --- |
| 在几个 Word 之间来回复制粘贴 | 录一次，全部模板自动填好 |
| 手工拆姓名、身份证号、地址 | 粘贴原始文本，本地规则自动识别 |
| 文件名乱、重复生成互相覆盖 | `期末成绩_张三_19900101` 这种名字也能自动生成 |
| 不敢用在线工具，怕资料外泄 | 全程本机运行，不联网、不上传 |
| Word 开着修订，填完打印全是痕迹 | 输出自动接受修订，打印就是正式版 |

适合银行、政务、保险、行政这类**固定模板 + 大量重复填表**的场景。

---

## 快速开始

### 桌面版（Windows）

下载 `DocFill-v1.2.1.exe`，双击即可，不用安装。

想要更快的启动速度或批量部署，下载 `DocFill-v1.2.1-portable.zip`，解压后运行 `DocFill/DocFill.exe`（整个 `DocFill` 文件夹一起拷走）。

### 网页版（全平台，含信创 ARM）

从 Release 下载 `DocFill-v1.2.1-web.zip` 解压（或直接用仓库源码），在解压目录执行：

```bash
# 1. 装依赖（只需一次；等价于 pip install python-docx openpyxl）
python -m pip install -r requirements-web.txt

# 2. 启动
python start.py
```

浏览器会自动打开界面。Linux / macOS 上把 `python` 换成 `python3`。

**离线环境**装依赖：在有网的机器执行 `pip download python-docx openpyxl -d ./pkgs`，
把 `pkgs` 拷到目标机，再执行 `python -m pip install --no-index --find-links=./pkgs python-docx openpyxl`。

> 想让同事也能访问？在网页 **设置 → 内网共享** 里打开并设好口令，**保存后立即生效、不用重启**。
> 把地址栏「**发给同事**」那一格里的内网地址发给同一网络的同事即可——`127.0.0.1` 只是你自己这台电脑，发给别人打不开。

---

## 主要能力

- **智能粘贴**：整段客户资料粘进去，自动认出姓名、身份证、手机号、单位、地址、日期。
- **批量名单**：Excel / CSV 导入，每行一个人；没填完的可以接着补，不会重做。
- **文件名随心定**：写 `期末成绩_{{姓名}}`、`{{姓名}}-{{公司名}}`，支持切片 `{{身份证号[6:14]}}` 和函数。
- **变量公式**：`出生日期 = 身份证号[6:14]`、`总额 = 本金 + 利息`，填一个值自动算出另一个。
- **生成前查错**：身份证位数、手机号格式当场标出，别等盖完章才发现填错。
- **格式不乱**：只换要填的文字，字体、表格、页边距一律不动，页数保持原样。
- **老模板自动转**：`.doc` / `.xls` 启动时自动转成新格式（需本机有 WPS / Office）。
- **台账与打印**：每批生成后自动汇总进 Excel 总表，可直接送打印机。

完整功能清单见 [docs/使用说明.md](docs/使用说明.md)。

---

## 模板怎么写

在 Word / Excel 里，把要填的位置写成双大括号：

```text
{{姓名}}    {{身份证号}}    {{申请日期}}    {{备注?}}
```

- 变量名用中文、字母、数字、下划线
- 加 `?` 表示可选项，生成前不会提醒
- 模板根目录下**每个一级子文件夹代表一项业务**

```text
模板根目录/
├── 公务卡申请/
│   ├── 申请表.docx
│   └── 信息登记表.xlsx
└── 信用卡激活/
    └── 激活申请表.docx
```

---

## 界面预览

| 桌面版 | 网页版 |
| --- | --- |
| ![智能粘贴](docs/screenshots/smart-paste.png) | ![网页版单人填充](docs/screenshots/web-single.png) |

---

## 版本

**当前版本 v1.2.1**

- 网页版模板区新增**全局搜索**：一处搜模板名、业务名、变量名，跨全部业务；点结果自动切到所属业务并高亮
- 新增「当前业务 / 全部业务」视图切换、**最近使用**快捷条；`Ctrl+K` 或 `/` 聚焦搜索，`↑↓` 选择、`Enter` 打开
- 自动记住上次用的业务，以及每个业务上次选中的模板
- 内网共享开关与端口**保存即生效**（约 0.2 秒热切换监听，无需重启）；仅本机模式不再显示"发给同事"，避免发错地址
- 仅本机模式下地址栏只展示本机地址，共享开启后才出现"发给同事"内网地址栏

历史版本更新记录见 [CHANGELOG.md](CHANGELOG.md)。

---

## 文档

| 文档 | 内容 |
| --- | --- |
| [docs/使用说明.md](docs/使用说明.md) | 桌面版完整说明 |
| [docs/网页版教程.md](docs/网页版教程.md) | 网页版从安装到生成 |
| [CHANGELOG.md](CHANGELOG.md) | 历次更新记录 |

---

## 从源码运行（开发者）

```bash
git clone https://github.com/daokunn/docfill.git
cd docfill
python -m pip install -r requirements.txt

python main.py        # 桌面版
python start.py       # 网页版
```

打包桌面版：`python -m PyInstaller build.spec --noconfirm`

---

## 许可

[MIT](LICENSE) © daokunn
