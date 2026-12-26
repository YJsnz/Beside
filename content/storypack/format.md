# StoryPack 清单格式 — 版本 1

状态：P03-01 的形式化最小清单规范。

本文档定义唯一被接受的 StoryPack 清单格式，版本 1。
它本身是一种正式格式，并且**独立于 demo 清单**：demo 字段、demo 示例及
其他拼写变体不属于本模式，无法通过验证。不存在隐式转换或兼容模式。
参考验证器为 `content/storypack/validator/manifest.py`，仅使用 Python 3.10
标准库。

规范性关键词 **MUST**、**MUST NOT** 和 **MAY** 用作严格符合性要求。

## 1. 文档与值规则

1. 清单是单个 UTF-8 JSON 文档，其顶层值为对象。文件加载器接受可选的 UTF-8
   BOM，拒绝格式错误的 JSON，拒绝重复的对象键，并拒绝非标准常量
   `NaN`、`Infinity` 和 `-Infinity`。
2. 本模式中的每个对象都是**封闭的**。未为该对象列出的键均无效，包括扩展键。
   所有键均区分大小写。
3. 除非明确标记为*可选*，下文列出的每个字段都是必填的。
   `null` 绝不接受作为必填值的替代。
4. **非空白字符串**是至少包含一个非空白 Unicode 码点的 JSON 字符串；参考检查为
   `isinstance(value, str) and value.strip() != ""`。字符串不会去除首尾空白，
   也不会进行 Unicode 规范化。前后空白会被保留，并且是值的一部分。
5. 类型为 **integer** 的值必须是 JSON 整数，且不能是布尔值。
   布尔值、诸如 `1.0` 的浮点数、数字字符串和 `null` 即使数值相等也无效。
   版本 1 中没有浮点字段。
6. 数组是有序的 JSON 数组。`sources`、`assets` 和 `segments` 必须至少包含一个
   元素。数组内对象的字段按其从零开始的索引进行验证，例如
   `segments[0].audio.endMs`。

## 2. 完整示例

以下是一个完整且有效的版本 1 清单。两个资产文件将分别包含 32 字节的
`ID3 storypack fake audio payload` 和 28 字节的
`\x89PNG\r\n\x1a\nstorypack fake cover`；它们声明的大小和 SHA-256 摘要与
这些字节匹配。

```json
{
  "manifestVersion": 1,
  "bookId": "book-the-tide",
  "editionId": "edition-en-2026",
  "packRevision": 1,
  "language": "en",
  "narrationId": "narration-en-001",
  "title": "The Tide",
  "rights": {
    "scope": "Worldwide, text and audio, library use",
    "expiresAt": "2030-12-31T23:59:59Z",
    "reviewReference": "rights-review-2026-014"
  },
  "sources": [
    {
      "id": "source-manuscript",
      "provenance": "Publisher manuscript, 2026 edition"
    },
    {
      "id": "source-audio",
      "provenance": "Publisher narration timing sheet, 2026 edition"
    }
  ],
  "assets": [
    {
      "path": "audio/chapter-01.mp3",
      "size": 32,
      "sha256": "ca6d8fe43cde3aeef6d36b6d28d03538d05495eadd2b869bc7958b25e3184635",
      "durationMs": 7000
    },
    {
      "path": "images/cover.png",
      "size": 28,
      "sha256": "3b38773c2316d828879b3200621cce531a625d0fb7c59fecc087d63f84bbdf12"
    }
  ],
  "segments": [
    {
      "segmentId": "seg-001",
      "page": 1,
      "chapterId": "chapter-01",
      "text": "The tide came in.",
      "audio": {
        "asset": "audio/chapter-01.mp3",
        "startMs": 0,
        "endMs": 4000
      },
      "sourceId": "source-manuscript"
    },
    {
      "segmentId": "seg-002",
      "page": 2,
      "chapterId": "chapter-01",
      "text": "It filled every pool.",
      "audio": {
        "asset": "audio/chapter-01.mp3",
        "startMs": 4000,
        "endMs": 7000
      },
      "sourceId": "source-manuscript"
    },
    {
      "segmentId": "seg-003",
      "page": 3,
      "chapterId": "chapter-02",
      "text": "By evening the shore was still.",
      "audio": {
        "asset": "audio/chapter-01.mp3",
        "startMs": 0,
        "endMs": 3000
      },
      "sourceId": "source-audio"
    }
  ]
}
```

该示例说明了若干允许的情形：前两个 segment 位于同一章节的第 1 页和第 2 页，
它们的区间在 4000 ms 处相接，第 2 章从 0 ms 重新开始使用同一音频资产，
封面资产未被任何 segment 引用，并且 `durationMs` 仅出现在用作音频的资产上。

## 3. 顶层对象

| 字段 | JSON 类型 | 约束与含义 |
| --- | --- | --- |
| `manifestVersion` | 整数 | 必须恰好等于 `1`。任何其他值，包括 `"1"`、`1.0` 或 `true`，均无效。这是唯一受支持的版本。 |
| `bookId` | 字符串 | 书籍的非空白标识符。不透明；按精确字符串比较。 |
| `editionId` | 字符串 | 版次的非空白标识符。不透明；按精确字符串比较。 |
| `packRevision` | 整数 | 正整数（`>= 1`）。修订号，不是语义化版本字符串；没有上限。 |
| `language` | 字符串 | 非空白语言声明。预期携带 BCP 47 标签，但版本 1 仅检查其为非空白字符串；不会解析或消解该标签。 |
| `narrationId` | 字符串 | 旁白的非空白标识符。不透明；按精确字符串比较。 |
| `title` | 字符串 | 非空白的可读标题。Unicode 文本按提供内容原样保留。 |
| `rights` | 对象 | 权利声明；模式见第 4 节。 |
| `sources` | 数组 | 非空的 source 对象列表；模式见第 5 节。 |
| `assets` | 数组 | 非空的 asset 对象列表；模式见第 6 节。 |
| `segments` | 数组 | 非空且有序的 segment 对象列表；模式见第 7 节。 |

不允许任何其他顶层字段。特别是 `version`、`formatVersion`、
`demo`、`slides`、`pages` 以及任何仅 demo 使用的属性都是未知字段，
会使清单无效。

## 4. `rights` 对象

`rights` 必须是恰好包含以下三个字段的对象；所有字段均为必填。

| 字段 | JSON 类型 | 约束与含义 |
| --- | --- | --- |
| `scope` | 字符串 | 非空白、不透明的预期权利范围声明。验证器不解释也不评估所声明的范围是否充分或准确。 |
| `expiresAt` | 字符串 | 带强制时区的 RFC 3339 时间戳，例如 `2030-12-31T23:59:59Z`。确切语法见下文。 |
| `reviewReference` | 字符串 | 非空白、不透明的权利审查记录引用。不会解析它，也不会对照任何外部系统检查它。 |

`expiresAt` 语法（`T` 和 `Z` 存在时必须为大写）：

```text
date-fullyear "-" date-month "-" date-mday "T"
time-hour ":" time-minute ":" time-second
[ "." 1*9DIGIT ]
( "Z" / ( "+" / "-" ) time-hour ":" time-minute )
```

所有数字组成部分均为 ASCII 数字。日期和时间必须是真实日历值：
月份 `01`–`12`，日期对应当月当年有效（包括闰年），小时 `00`–`23`，
分钟 `00`–`59`，秒 `00`–`59`（拒绝闰秒 `60`）。小数秒可有 1 至 9 位数字。
数字偏移量的小时必须在 `00`–`23` 范围内，分钟必须在 `00`–`59` 范围内。
像 `2030-12-31` 这样的纯日期字符串以及没有时区的时间戳均无效。
仅验证语法和日历有效性；绝不与当前时钟比较。

## 5. `sources` 数组

`sources` 必须是非空对象数组。每个 source 对象恰好包含以下两个必填字段：

| 字段 | JSON 类型 | 约束与含义 |
| --- | --- | --- |
| `id` | 字符串 | 非空白 source 标识符。在所有 source 中必须按精确字符串相等唯一。 |
| `provenance` | 字符串 | 非空白、不透明的 source 来源说明。不对 URL、模式或真实性作任何要求。 |

Source 由 `segments[].sourceId` 引用（第 8 节）。允许存在未被任何 segment
引用的 source。比较前不会对 source 标识符进行规范化、大小写折叠或去除空白。

## 6. `assets` 数组

`assets` 必须是非空对象数组。每个 asset 对象有三个必填字段和一个可选字段：

| 字段 | JSON 类型 | 约束与含义 |
| --- | --- | --- |
| `path` | 字符串 | 安全的相对路径（第 9 节）。在所有 asset 中必须按精确字符串相等唯一。此路径是资产的唯一标识符。 |
| `size` | 整数 | 声明的文件大小，单位为字节；必须 `>= 0`。结构上允许为零，尽管真实媒体资产通常非空。 |
| `sha256` | 字符串 | 声明的完整资产文件 SHA-256 摘要：恰好 64 个字符，每个均为小写 `0-9a-f`。不接受任何 `sha256:` 前缀、大写十六进制、空白或更短/更长的值。 |
| `durationMs` | 整数 | *可选。* 声明的资产时长，单位为毫秒；存在时必须为正整数（`>= 1`）。对于被 `segments[].audio.asset` 引用的每个资产，该字段必须存在；见第 7 节。 |

Asset 可以是任何媒体类型。版本 1 没有媒体类型字段：资产通过路径标识，
当 segment 的 `audio.asset` 引用某个资产时，该资产即被视为音频资产。
不要求每个资产都被引用；例如封面图片可以出现在 `assets` 中而不出现在任何
segment 中。未被引用的资产可以省略 `durationMs`；若包含 `durationMs`，
该值仍必须为正整数。

`size` 和 `sha256` 在请求文件验证之前只是元数据（第 10 节）。没有 pack
根目录时，验证器不检查文件是否存在或与其匹配。

## 7. `segments` 数组

`segments` 必须是非空 segment 对象数组。数组顺序即规范的阅读和播放顺序；
没有单独的顺序编号。每个 segment 对象恰好包含以下六个必填字段：

| 字段 | JSON 类型 | 约束与含义 |
| --- | --- | --- |
| `segmentId` | 字符串 | 非空白 segment 标识符。在所有 segment 中必须按精确字符串相等唯一。 |
| `page` | 整数 | 正整数页码（`>= 1`）。页码不必连续或唯一，但在数组顺序中必须非递减（第 8 节）。 |
| `chapterId` | 字符串 | 非空白章节标识符。共享同一章节的 segment 在数组中必须连续（第 8 节）。 |
| `text` | 字符串 | 与该 segment 关联的非空白文本。按不透明 Unicode 文本处理；见第 11 节。 |
| `audio` | 对象 | 音频时间对象；见下文。 |
| `sourceId` | 字符串 | 非空白字符串，必须恰好等于 `sources` 中某个 source 的 `id`。 |

`audio` 对象是封闭的，恰好包含以下三个必填字段：

| 字段 | JSON 类型 | 约束与含义 |
| --- | --- | --- |
| `asset` | 字符串 | 安全的相对路径（第 9 节），必须恰好等于 `assets` 中某个资产的 `path`。 |
| `startMs` | 整数 | 区间开始时间，单位为毫秒；必须 `>= 0`。 |
| `endMs` | 整数 | 区间结束时间，单位为毫秒；必须 `>= 0` 且严格大于 `startMs`。 |

声明的区间是所引用音频资产时间线上的半开范围 `[startMs, endMs)`。
当且仅当 `endMs > startMs` 时，该区间非空。

被引用的资产必须声明 `durationMs`，并且区间必须落在该声明时长内：

```text
0 <= startMs < endMs <= referencedAsset.durationMs
```

`durationMs` 是资产对象的属性，而不是 segment `audio` 对象的属性。
`audio` 没有 `durationMs`、`path` 或其他字段；在其中放入这些字段属于
未知字段错误。

## 8. 标识、引用与顺序

### 8.1 唯一性

以下标识符在其集合内必须唯一，使用精确字符串比较（区分大小写、不裁剪空白、
不进行 Unicode 规范化）：

- `sources[i].id` — 在所有 source 中唯一。
- `assets[i].path` — 在所有 asset 中唯一。
- `segments[i].segmentId` — 在所有 segment 中唯一。

页码、章节、旁白 ID 和标题不要求唯一。
多个 segment 可以共享同一页码、章节或音频资产。多个资产可以指向内容相同但
路径不同的文件。

### 8.2 引用

- 每个 `segments[i].sourceId` 必须解析到某个 `sources[j].id`。悬空的
  source 引用无效。
- 每个 `segments[i].audio.asset` 必须解析到某个 `assets[j].path`。悬空的
  资产引用无效。
- 解析到的音频资产必须包含 `durationMs`；否则无法检查音频边界，清单无效。
- 引用按精确字符串匹配。不存在 URI 解析、引用与资产声明之间的相对路径
  规范化、回退查找或大小写不敏感匹配。
- 允许存在未被引用的 source 和未被引用的资产。不要求清单使用每个已声明条目。

### 8.3 阅读顺序

本小节所有规则均按 `segments` 数组顺序应用。

1. **页码顺序。** `page` 必须非递减。后出现的 segment 可以具有相同或更大的
   页码；不得具有更小的页码。允许页码跳号。
2. **章节连续性。** 所有具有相同 `chapterId` 的 segment 必须形成一个连续段。
   一旦数组从章节 A 变为另一个章节 B，章节 A 不得在后面再次出现。
   章节 ID 不要求特定命名模式或数字顺序。具有无效 `chapterId` 的 segment
   不会使清单有效，但就错误报告而言，顺序检查是在结构上有效的值上进行的。
3. **章节内以及资产内的音频区间顺序。** 对于同一章节中引用同一音频资产的
   每一对 segment，后出现的 segment 的 `startMs` 必须大于或等于该章节中
   该资产上所有更早 segment 的最大 `endMs`。等价地，同一章节内同一资产上的
   半开区间必须有序且不重叠：
   - 允许相接：`previousEndMs == nextStartMs`；
   - 允许间隔：`previousEndMs < nextStartMs`；
   - 重叠或倒退无效：`nextStartMs < previousEndMs`。

推论与允许情形：

- 不同章节可以在同一音频资产上各自从 `0 ms` 开始。时间线比较限定于
  `(chapterId, audio asset path)`。
- 同一章节中不同音频资产上的区间不进行重叠比较；每个资产有自己的时间线。
- 一个章节可以使用多个音频资产。顺序检查分别独立应用于每个
  `(chapterId, assetPath)` 对。
- 空区间（`endMs <= startMs`）、负时间和超出所引用资产 `durationMs` 的区间
  始终无效，即使该章节中没有其他 segment 使用该资产也是如此。

## 9. 安全相对路径

`assets[].path` 和 `segments[].audio.asset` 使用相同的词汇路径规则。
路径仅当**以下所有条件**均成立时才有效：

1. 它是非空白字符串。
2. 它是相对路径，且仅使用 `/` 作为分隔符。不得以 `/` 开头、以 `/` 结尾，
   也不得包含空组件（`//`）。
3. 任何组件都不是 `.` 或 `..`。特别是，任何位置的 `..` 遍历都无效，包括
   `../file`、`a/../../file` 和 `a/../b`。
4. 它不包含反斜杠（`\`）。即使在非 Windows 平台上运行，Windows 风格路径
   或 UNC 路径也无效。
5. 它不包含冒号（`:`）。因此，盘符路径（`C:/...`、`C:file`）、类 URI 前缀
   以及 Windows 备用数据流语法均无效。
6. 它不包含以下任何字符：`<`、`>`、`"`、`|`、`?`、`*`。
7. 它不包含 Unicode 控制字符（通用类别 `Cc`，包括 NUL 和换行），也不包含
   代理项码点（通用类别 `Cs`）。
8. 任何组件都不以点（`.`）或空格（U+0020）结尾。例如，
   `audio/name.` 和 `audio/name ` 无效。
9. 任何组件都不是保留的 Windows 设备名，比较时取第一个 `.` 之前的部分并
   忽略大小写：`CON`、`PRN`、`AUX`、`NUL`、`COM1` 到 `COM9`，以及 `LPT1`
   到 `LPT9`。因此 `CON`、`con.mp3`、`NUL.txt` 和 `audio/COM1` 无效，
   而 `console.mp3`、`COM10` 和 `COM0` 不属于保留名。该规则在所有平台上
   执行，以确保 pack 可移植。

只要满足上述规则，路径组件中允许使用 Unicode 字符。路径**不**进行 Unicode
规范化，也不进行大小写折叠：两个路径仅当其码点序列完全相同时才相等。
有效路径可以包含内部或前导空格、非 ASCII 字母，以及文件名中的前导点，
例如 `.cover.png`。

这些是对所声明字符串的词汇检查。它们不能证明文件存在，也不能证明路径位于
磁盘上的某个特定目录内。启用可选文件验证时，运行时解析和包含性会按第 10 节
所述单独检查。

## 10. 校验和与可选文件验证

### 10.1 元数据验证

结构验证始终检查资产元数据：

- `path` 遵守第 9 节且唯一；
- `size` 是 `>= 0` 的整数；
- `sha256` 恰好是 64 个小写十六进制字符；
- `durationMs`（若存在）是 `>= 1` 的整数，并且当资产被某个 segment 的
  `audio.asset` 引用时必须存在；
- 每个 segment 的 `audio` 区间非空，且结束时间不晚于所引用资产声明的
  `durationMs`。

没有 pack 根目录时，不会打开任何资产文件。只要声明的哈希和大小格式正确，
即使不存在对应文件，清单也能通过结构验证，因为文件存在性和内容不属于清单
文档本身。

### 10.2 针对 pack 根目录的验证

参考 API 可以选择性地将声明元数据与实际文件比较：

```python
validate_manifest(manifest, root=pack_root)                  # verifies files
validate_manifest(manifest, root=pack_root, verify_files=True)   # verifies files
validate_manifest(manifest, root=pack_root, verify_files=False)  # metadata only
validate_manifest(manifest)                                  # metadata only
```

- `verify_files=None`（默认）仅在提供 `root` 时验证资产文件。
  `verify_files=True` 要求提供 `root`。`verify_files=False` 从不打开资产文件，
  即使提供了 `root`。
- `root` 可以是字符串或 `os.PathLike`；在打开任何资产之前，它会被解析为
  真实目录。根目录不存在、不是目录或不可读均为错误。
- 每个声明的资产路径会拼接到已解析根目录下并完全解析。其解析后目标必须仍
  位于已解析根目录内；符号链接、联接点或其他解析后位于根目录之外的路径会被
  拒绝，且不会读取目标。解析后目标仍在根目录内的符号链接是允许的。
- 目标必须是常规文件。缺少目标、目录以及其他非常规目标都会被拒绝。
- 对每个可读的常规文件，验证器计算完整文件内容的实际字节数和 SHA-256 摘要，
  并将二者分别与声明的 `size` 和 `sha256` 比较。任一不匹配均为错误。
- 如果声明的元数据字段在结构上无效（例如 `size` 不是整数或 `sha256` 为
  大写），则不尝试对应的比较；该结构错误已使清单无效。
- 启用验证时，资产条目按声明顺序检查。未被引用的资产也会被验证。磁盘上未
  声明在 `assets` 中的额外文件会被忽略。
- 文件验证只读；它从不写入、执行、解析、解码或以其他方式检查音频或图像
  格式。特别是，`durationMs` 是声明元数据，**不是**从音频文件测量得到的。
- 词汇路径检查加上已解析目标包含性旨在防止意外读取所提供根目录之外的
  文件。它不是针对并发文件系统变更的加固沙箱，也不会使 pack 安全或可信。

`validate_manifest_file(path, root=..., verify_files=...)` 加载 UTF-8 JSON
文件，然后应用相同规则。命令行接口公开相同行为，例如：

```text
python content/storypack/validator/manifest.py manifest.json --root ./pack
python -m content.storypack.validator.manifest manifest.json --root ./pack
```

提供 `--root` 会启用文件验证；`--verify-files` 要求提供 `--root`。
退出状态为：有效清单返回 `0`，验证或输入文件错误返回 `1`，错误会打印到
标准错误；格式错误的命令行用法遵循标准 `argparse` 退出状态 `2`。

## 11. Unicode、文本与偏移

- 所有文本字段都是 JSON 字符串。JSON 转义由 JSON 解析器解码；解码后的字符串
  不进行规范化（NFC、NFD、NFKC 或其他），并按提供内容原样保留。非空白检查
  会考虑 Unicode 空白，但除此之外，验证不限制 `title`、`text`、`provenance`、
  标识符或其他非路径字符串字段中的文种或字符。
- **版本 1 不定义任何字符偏移或文本范围。** 没有用于码点索引、UTF-16 代码
  单元索引、UTF-8 字节偏移、字素索引、词跨度或高亮范围的字段。因此本格式中
  任何地方都不使用 Unicode 码点偏移，实现**不得**根据 `text`、`startMs`、
  `endMs` 或 segment 边界的存在推断此类偏移。
- `text` 是不透明的。Segment 边界和毫秒音频区间并不表示在对应区间内朗读了
  给定数量的字符、词或码点。自行添加文本对齐或高亮的消费者必须定义并验证
  自己的偏移单位；该数据不属于版本 1 清单。
- 音频计时仅以相对于所引用音频资产的整数毫秒表示，如第 7 节和第 8 节所规定。

## 12. 权利、审查及验证不授予的内容

`rights` 记录的是声明；它并不确立许可。通过结构验证和可选文件验证的任意
组合**并不授予、转让或暗示任何访问、复制、分发、表演、展示、修改或以其他
方式使用该 pack、其文本、其音频或任何其他资产的许可、许可证、权利清理或
授权**。

特别是，验证器：

- 仅检查 `rights.expiresAt` 的 RFC 3339 语法和日历有效性；不与当前时间比较，
  因此已过期的时间戳可以通过结构验证；
- 仅将 `rights.scope` 和 `rights.reviewReference` 检查为非空白字符串；不验证
  范围是否充分、是否发生过审查、引用是否存在，也不验证被引用的审查是否批准
  了该 pack；
- 不验证 `sources[].provenance` 的真实性、所有权、完整性或法律充分性；
- 不检查发布清单的个人或组织是否持有任何特定司法辖区、媒体、受众或用途所需
  的权利；
- 不通过签名或可信时间戳认证清单，也不使资产校验和成为所有权或法律完整性
  的证明；校验和匹配仅表示读取时本地字节与声明摘要一致；
- 不认证无障碍性、内容适宜性、安全性，也不认证对任何法律或政策的符合性。

成功通过验证的结果**不得**被呈现为权利清理，也不得作为允许分发的证据。
权利持有人、出版商和分销商仍有责任获取并执行适用于其使用的许可，消费者
必须独立于本验证器作出自己的授权决定。

## 13. 参考验证器行为

参考模块是 `content/storypack/validator/manifest.py`。它没有外部依赖，
也不执行网络、git、硬件或写入操作。它公开：

- `MANIFEST_VERSION = 1`；
- `validate_manifest(manifest, root=None, *, verify_files=None)` — 验证已解析的
  JSON 值，成功时原样返回；
- `validate_manifest_file(path, root=None, *, verify_files=None)` — 读取 UTF-8
  JSON 清单文件，拒绝不可读输入、格式错误的 JSON、重复的 JSON 对象键以及
  `NaN`/`Infinity`，然后进行验证；
- `ManifestValidationError(ValueError)` — 任何失败都会引发。其 `errors` 属性是
  人类可读字符串列表，每个字符串以字段路径开头，例如
  `segments[0].audio.endMs: ...` 或 `assets[1].sha256: ...`。
  结构验证在一次遍历中收集所有能发现的错误；请求的文件错误会追加在后面。

仅接受 `manifestVersion` `1`。每一层都拒绝未知字段，因此使用 demo 或旧版
字段名的文档不会被接受为版本 1 清单。未来的清单版本需要有自己的规范和
验证器；版本 1 不会静默地重新解释它。
