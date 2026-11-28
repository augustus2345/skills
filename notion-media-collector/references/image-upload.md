# 图片准备与真正上传

此 skill 的“上传”指图片二进制内容进入 Notion 托管存储，并成功绑定对应文件属性。把 URL 写入 file 属性、页面 cover 或正文，都不自动满足此要求。

## 准备图片

脚本需要 Python 3.10+ 和 Pillow；先检查 `python3 -c 'import PIL'`。缺失时可在临时虚拟环境安装 Pillow，不修改全局环境或仓库依赖。`prepare_image.py` 从本地文件或 HTTP(S) 实际图片地址读取，限制输入／输出为 20 MiB，验证真实图片内容和尺寸，纠正 EXIF 方向、去除元数据，输出可上传的 JPEG／PNG／WebP。它不生成、裁切或拉伸画面。

```sh
python3 scripts/prepare_image.py '实际图片URL' --output /tmp/media-poster.jpg
```

路径相对于 skill 目录；在其他工作目录执行时改用脚本绝对路径。图片站确实需要来源页时可加 `--referer '实际作品页URL'`；不复制会话 Cookie。默认最短边至少 200 像素；确无更大原图时可显式降低 `--min-short-edge`，并说明图片较小。输出 JSON 含绝对路径、尺寸、格式、MIME、字节数、SHA-256；脚本拒绝覆盖已有文件。

查看实际输出图，核对作品与版本。使用与输出扩展名一致的文件名申请上传。

## 使用 Notion 连接器

1. 调用当前连接器的文件上传准备工具（当前名称为 `notion_create_file_upload`，前缀可能不同），传实际文件名。读取返回的 `upload_url`、全部 `upload_headers` 和上传 ID（如提供）。不要把凭据打印到日志。
2. 将仅含 `upload_url`、`upload_headers` 的 JSON 通过 stdin 交给 `scripts/upload_image.py`。使用可结构化传 stdin 的运行环境；或通过文件 API 写入临时 JSON（权限 0600），执行 `--prepare-json`，随后立即删除。不能把 JSON／签名 URL 拼进 shell 命令或提交到仓库。
3. 脚本发送**恰好一次** multipart/form-data POST，表单字段为 `file`，保留全部返回 headers，按实际文件填 MIME。网络超时／服务端错误后不自动重复 POST；先按连接器可用的上传状态或目标页核验恢复。
4. 脚本返回响应 JSON。检查语义成功，不能只看 HTTP 200。根据当前响应读取实际 `file_upload` ID／状态或连接器的稳定文件引用。若仅有 `markdown_source`／`suggested_markdown`，按当前连接器文档选择文件属性支持的表示；正文图片语法不能代替文件属性值。没有可验证的文件 ID／引用时停止图片绑定并说明。
5. 用上传 ID 在 create/update 的文件属性中绑定。当前 MCP 属性支持这种**结构化数组**（这里只展示属性片段，不能直接当 REST 请求）：

```json
{
  "海报": [
    {"type": "file_upload", "file_upload": {"id": "本次实际返回的上传ID"}}
  ]
}
```

同一次上传的 ID 可以复用于同一作品的其他图片位置。电影主库另填「横版海报」，剧集另填「横版展示图」，书籍／游戏改用「封面」。工具 schema 改变时按实时接口调整，不把外链当兼容降级。

6. 核对 create/update 返回结果；若没有文件托管／绑定证据，fetch 目标页相应文件属性。Notion 托管的文件可能返回 `file` 类型、稳定文件引用，或临时签名下载链接；结合上传 ID 的绑定结果确认。不要因一个 URL 非空就断言已上传，也不要把签名 URL 作为下次写入的持久值。

脚本调用（从 stdin 读取准备响应）：

```sh
python3 scripts/upload_image.py /tmp/media-poster.jpg
```

如果确需临时文件输入：

```sh
python3 scripts/upload_image.py /tmp/media-poster.jpg --prepare-json /tmp/media-upload-private.json
```

脚本只完成二进制传输；**不会创建条目、不会修改文件属性**。仍需执行上面的绑定与验证步骤。它不读取或要求长期 `NOTION_TOKEN`。

## 能力缺失与恢复

- 上传接口不可用时，优先报告缺少此能力；仅在已有明确授权的 Notion API 凭据／通道可用时按官方流程接入，不扫描磁盘找密钥。不能悄悄存外链。
- 主海报未上传成功时不创建新记录；已有页的独立状态更新可完成，但补图需标注待处理。
- 上传成功但创建／绑定结果不明时，先按作品身份查重并读回目标页；已有页只补绑缺失字段，不重复创建。
- 上传请求已经发送、响应丢失时，不能假定文件未上传后重发同一准备 URL。核验上传状态；确需重新准备时只处理当前图片，并保留已确认的条目。
- 保留本次内存中的来源、SHA-256、上传 ID和页 URL。临时凭据使用后删除；上传 URL、headers 和签名下载 URL 不入永久记录。

官方参考：[文件上传与附件绑定](https://developers.notion.com/guides/data-apis/uploading-small-files)、[上传文件与外链的区别](https://developers.notion.com/reference/file-object)。连接器的请求形式仍以当前工具 schema 为准。
