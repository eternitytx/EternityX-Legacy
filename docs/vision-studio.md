# Studio 图片库

## 入口和资源

登录后从主工具栏「图片检索」、历史资料库或 `#images` 打开。内部入口为 `window.recallImages()`。由集成端在 HTTP 与 HTTPS 静态资源清单中提供 `/images.js` 和 `/images.css`。沿用同源脚本、样式和请求，图片只需 CSP 的 `img-src 'self' data:`。预览用内存中的数据 URL，不需要外站、blob: 或新增内联脚本权限。

本机 HTTP 的 localhost、127.0.0.1、[::1] 支持 `#images:<一次性登录码>`。读取时立即清除 fragment，结束当前标签页旧会话，走现有本地登录接口，成功后打开图片库。浏览器只沿用 Studio 原有会话存储，不记录一次性码。HTTPS 不处理此登录方式。登录码只用于身份交换，归属待核以服务端 review 为准。

## JSON 接口

所有操作经 `api("studio/images", body)`，本地 POST /v1/studio/images，网页 POST /studio/images。身份由当前会话提供。界面不提交项目、用户、模型地址或密钥。

| op | 附加字段 | 界面使用 |
| --- | --- | --- |
| list | offset、limit=24 | 分页浏览 |
| search | query 或 image，支持同时传入，limit=24 | 本地文字检索与轻量图片指纹比对 |
| similar | id、limit=24 | 查找相似图片 |
| get | id | item 含完整描述和文字，顶层 image 为纯 Base64，mime 为 image/jpeg 或 image/png |
| upload | image、可选 title | 只存本机，duplicate=true 时提示已存在，不覆盖、不自动识别 |
| analyze、retry | id、consent=true | 每次由用户确认服务商、模型和风险后独立提交 |
| question | id、version、question、consent=true | 同步单图问答，最多 400 字，只返回当次回答、诊断与用量。撤权或版本变化丢弃回答 |
| edit | id、caption | 保存 1 至 500 字的手动描述 |
| access | id、enabled | 单张图片的私人客户端检索权限 |
| delete | id | 两次确认，成功返回 ok=true |

有版本号的卡片在 analyze、retry、edit、access、delete 时同时提交整数 version。除删除外写操作返回 item，随后读取最新详情。过期或权限失败时清除旧结果，手动刷新。后端需复核身份、空间、版本和权限，并在重新识别或编辑后关闭客户端可见性。取消只能停止浏览器等待，已经提交的写操作可能生效。

list、search、similar 返回 items、total、review 和 engine。请明确返回布尔 review，只有 false 才显示上传、手动描述及授权。true 时标注「归属待核」，保留本地检索、查看、手动确认识别、重试和移除索引。历史附件 legacy 或待核空间的删除仅移除索引，服务端须保留历史原件。protected 图片不可发起云端识别、重试或开启客户端授权，普通空间仍允许手动修正。编辑区和确认框均说明保存会替换当前描述、清除旧 OCR 和推断标签、保留本地颜色标签并关闭私人客户端检索。

engine.vlm 表示云端识别可用，provider 与 model 用于确认，ready 表示本机图片处理工具可用。无云服务时仍可在普通空间编辑描述和本地搜索。卡片 origin 区分 ov、cloud、manual 和 local。云端结果提示核对，展示实际返回的 model 和 usage。pending 时每 3 秒只读一次 get，最多 40 次，不重发参考图或识别请求。

## 文件与隐私

只接收单张 PNG 或 JPEG。浏览器先检查文件头与尺寸，超过 20 MiB、5000 万像素或单边 16000 像素时拒绝。浏览器重新编码去除原文件元数据，按比例缩至单边不超过 4096 像素、文件不超过 650 KiB，预览标出压缩和实际大小。大 PNG 可能转为白底 JPEG。库中原图为上传后的文件，浏览器不会修改源文件。拖放或粘贴默认只生成参考图预览，搜索不入库。

只有点击云端识别或重新识别并明确确认才提交 consent。图中可见文字、密钥、隐私仍可能进入云端，需用户预先检查。仅开启客户端检索时允许当前空间获授权的私人客户端查找标题、描述与文字片段。服务端负责实际模型调用、缩图、权限过滤和索引删除。

## 验证

在可用 Playwright 和 Chrome 的环境运行 `node tests/images_ui.cjs`，可设 CHROME_PATH、IMAGES_OUT。测试拦截网络，全程使用合成图与模拟响应。覆盖双布局、深浅色、桌面及触摸视口，含登录隔离、权限、诊断、分页、压缩、上传去重、确认与拒绝、取消竞态、过期清理。定位入口可用 `.images-open`、`.libroot [data-cmd=images]`、`#phSearch`、`#phFile`、`[data-img]`、`#phResults`、`#phReview`、`#phEdit`、`#phStatus` 和 `[data-photo]`。
