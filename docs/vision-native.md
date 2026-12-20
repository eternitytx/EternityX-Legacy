# macOS 图片信号提取器

本地编译使用系统 Swift、ImageIO、CoreGraphics 和 zlib。可执行文件不加载视觉模型，不使用 Apple Vision、Core ML 或 OCR。只读取标准输入，向标准输出写一行 JSON，无文件路径参数、网络请求、外部进程或图片日志。直接编译的命令行程序继承调用者的系统权限，需要强制权限隔离时由宿主配置沙盒。

```sh
work=$(mktemp -d "${TMPDIR:-/tmp}/signals.XXXXXXXX")
export TMPDIR="$work"
export CLANG_MODULE_CACHE_PATH="$work/modules"
xcrun swiftc -O mac/Vision.swift -o "$work/recall-image"
"$work/recall-image" < synthetic.png
"$work/recall-image" --similar < synthetic.jpg
python -B -m unittest discover -s tests -p test_vision_native.py -v
```

标准输入必须在单图之后关闭。调用方应检查退出状态，非零时丢弃结果。建议使用管道并限制并发和执行时间。输入和输出均按私人图片处理，避免向日志写入 JSON 或原图。

## 输入与返回值

仅接受至多 12 MiB 的单帧 PNG 或 8 位 Huffman JPEG，含常见渐进式 JPEG。单边最多 16384 像素，总计最多 3200 万像素，PNG 扫描行解压上限 128 MiB。检查 PNG 块 CRC、压缩流、滤波字节和逐行长度，以及 JPEG 帧、扫描、编码块和结束标记。拒绝 APNG、MPF、拼接图片、尾随数据和不支持的编码。容器检查不提供文件来源认证。

- width、height 是按 EXIF 方向校正后的原始像素尺寸。解码用于分析的图像最长边 2560，不放大。透明区域合成白底，PNG 的嵌入式 ICC 配置不保留。
- features 是 768 个有限浮点数，L2 范数为 1。快速模式只返回 width、height、features。
- 完整模式另含 ocr、labels、thumbnail、preview。ocr 固定为空字符串。labels 最多 6 项，按边缘多数色推测背景，按面积及颜色重心生成方位标签。不会提供物体、文字、场景或图表识别结果。
- thumbnail 和 preview 为不带前缀的纯 Base64 JPEG，解码后最长边分别不超过 360 和 896，最大分别为 100 KiB 和 600 KiB。重新绘制像素并剥除附加元数据。图中可见的文字和人物不会被遮挡。

## 相似度

建议将特征版本记为 `signal-v1`，与其他算法的向量隔离。用 sRGB 缩放图采样 96 × 96 个点，划成 12 × 12 个格子。每格按行依次输出居中亮度、红绿差、蓝色与红绿均值差、水平和垂直亮度差。720 项后接 RGB 三通道各 16 档的软分箱直方图，整体归一化。直接取点积即可计算余弦相似度。两种模式算法一致。

合成测试中，6 种图案各自的缩略图和预览图与原图比较，12 对得分为 0.99873–0.99998。不同图案交叉比较 15 对为 −0.37274–0.40644。1080 像素宽图片将色块边界平移 12 像素得到 0.99828。可先用 **0.96** 筛选缩放和重编码副本。该阈值只做候选排序，不能据此自动去重或删除。相似配色、相同版式但不同文字可能高分，大范围裁剪和旋转可能低分。尚未用真实图库标定阈值。
