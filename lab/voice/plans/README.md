# 《池塘纸船》童声录音准备

## 本地生成试验包

2026-12-28 已使用选定原始童声的生成参考，生成三页正文及三条固定回答。生成文件保存在本机私有目录。K1 Mini 的识别检查覆盖各段，部分同音字和措辞存在转写差异，逐字内容、衔接、音色及使用授权仍需人工核验。此试验包不可直接发布，也不能提供任意动态文本的同音色合成。

`lab.voice.split_pond_take` 按本次两条录音的静音边界分段。其他录音需先测定边界并更新脚本。资源输出目录必须不存在。

```powershell
python -B -m lab.voice.split_pond_take --story-take $storyWav --answer-take $answerWav --output private/pond-child
```

使用下文打包命令构建隔离测试包。验证时将 `BESIDE_PRIVATE_POND_PACK` 指向该 ZIP，运行 `python -B -m unittest discover -s tests -p test_pond_generated_pack.py -v`。测试模拟收音和输出，检查全文与三条回答及续读。审核编号只记录实际审核状态。

K1 可用生成的三段提问验证真实识别和 ALSA 空设备。设置 `BESIDE_PRIVATE_POND_PACK`、`BESIDE_PRIVATE_QUESTIONS` 和 `BESIDE_K1_ZIPFORMER` 后运行 `python3 -B -m unittest discover -s tests -p test_pond_k1_voice.py -v`。提问文件为本次 12 秒、48 kHz 双声道试验录音，三问各占四秒。测试将音频转换为 16 kHz 并调整电平，使用 `null` 输出。现场收音、扬声器延迟和听感仍需单独验证。

## 六页完整故事

在根目录运行以下命令生成正文、问答计划及逐条录音清单。路径须尚不存在，许可范围和到期时间填写实际获得的授权信息。

```powershell
python -B lab/voice/prepare_full_story.py private/pond-full-plan --rights-scope "实际授权范围" --expires-at "实际到期时间"
```

按 `recording-list.json` 将同一音色的 WAV 放入独立资源目录。使用下文所述的 `build_prepared_pack` 命令，将脚本和答案路径替换为生成的 `story.json` 和 `answers.json`，填写真实审核编号。六页正文和十二条答案均来自内部原创文本样例。模拟音频可验证打包流程，现场音色与逐字内容仍需人工核对。

正文见 [pond-child-story.json](pond-child-story.json)，答案、问法和对应原文见 [pond-child-answers.json](pond-child-answers.json)。本次需要六个 WAV，分别对应三页正文和三个答案。

| 相对资源目录的路径 | 内容 |
| --- | --- |
| `audio/seg-001.wav` | 池塘边，一只纸船轻轻落在水面上。 |
| `audio/seg-002.wav` | 微风吹过，纸船摇摇晃晃地漂向荷叶旁边。 |
| `audio/seg-003.wav` | 夕阳西下，纸船带着小小的愿望慢慢远航。 |
| `audio/answers/answer-001.wav` | 纸船轻轻落在水面上。 |
| `audio/answers/answer-002.wav` | 纸船漂向荷叶旁边。 |
| `audio/answers/answer-003.wav` | 夕阳西下，纸船慢慢远航了。 |

录音需使用已确认的童声，音色参考见 [voice reference](../reference/README.md)。当前参考只有短句，不能直接合成以上新句。请在导入前核对实际音色、逐字内容、自然衔接和使用授权。音色标识与审核编号由录音提供方填写，工具无法从 WAV 判断说话人或授权状态。

使用无压缩 PCM16 WAV，单声道或双声道，8–96 kHz，每段不超过 90 秒和 40,000,000 字节。三页正文的采样率和声道数须一致。将文件按表放在独立资源目录，避免把录音或来源凭据提交到公开仓库。建议使用被 Git 忽略的 `private/` 目录。

在仓库根目录运行以下命令，将路径及审核编号替换为实际值。输出文件必须尚不存在。

```powershell
python -B -m content.storypack.compiler.build_prepared_pack `
  --script lab/voice/plans/pond-child-story.json `
  --answers lab/voice/plans/pond-child-answers.json `
  --resources private/pond-child `
  --voice-id approved-storyteller-reference-v1 `
  --review-reference 实际审核编号 `
  --output build/storypack/pond-child-reviewed.zip
```

工具核对版次、音色声明、段落引用、WAV 格式及摘要，生成含答案索引的可安装书包。索引覆盖当前页及已读页的答案播放。问法由实验室联调入口从答案计划加载，正式发布前需接入经审核的知识库。

将审核后的 ZIP 和联调工程传到 K1 Mini，运行以下命令。先校验书包，再等待 NFC 扫描。开读后可主动提问，例如“纸船漂向哪里”，现场确认完整朗读、回答和续读。

```sh
python3 -B lab/voice/full_reading_check.py --run \
  --model .models/zipformer-rk3568-v1 --story child \
  --prepared-pack /实际路径/pond-child-reviewed.zip
```

## 纸船回答童声调整试验

本次仅替换 `answer-002.wav`，保留其余正文和答案。现场对比确认新回答自然且接近原选定童声，随后在 K1 Mini 确认提示音、回答和续读正常。资源保存在本机被忽略的 `private/pond-child-v2/` 和 `private/pond-child-v2-test.zip`，仅供内部试听。重新制作时，将有权使用的替换 WAV 放入独立资源目录，再按上面的打包命令填写实际审核编号。公开发布前需单独核验授权与全部音频。

现场联测可在上面的命令追加 `--monitor-floor 800 --monitor-multiplier 1.8`。该参数来自本次声卡摆位，其他环境需重新测量。测试过程不保存现场录音。
