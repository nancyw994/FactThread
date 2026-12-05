"""English UI text for the chat page (t245u).

The server's views carry their user-facing text in Chinese (the original product language; older pages, exports and
the golden tests depend on it). The chat page asks for English with the request header ``X-FactThread-Lang: en`` and
``translate`` maps every SYSTEM string of a JSON payload to English before it is sent:

* exact strings (``EXACT``), then templates for strings built with values (``TEMPLATES``; the values are translated
  recursively), then lists joined with Chinese separators, then short connective fragments (``FRAGMENTS``);
* user and source content is never touched: values under ``CONTENT_KEYS`` (claims, quotes, titles, page text, model
  explanations ...) pass through unchanged, and nothing is machine-translated - an unknown sentence stays as it is.

tests/test_ui_english.py checks that every Chinese UI literal in the modules that feed the chat views translates to
text without Chinese characters, so a new Chinese string without an English entry fails the suite."""

from __future__ import annotations

import re
from typing import Any

LANG_HEADER = "X-FactThread-Lang"
CJK = re.compile(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]")

# values that are user or source content (or model prose), never UI text
CONTENT_KEYS = frozenset({
    "claim", "original_claim", "normalized_claim", "source_quote", "quote", "quotes", "title", "body", "raw", "raw_reply",
    "text_excerpt", "snippet", "explanation", "query", "queries", "excerpt", "passage_text", "source_text", "article_text",
    "context", "sentence", "url", "final_url", "source_url", "article_source_url", "filename", "name", "user_text",
    "content", "message_text", "key_terms", "terms",
})
# a message's "text" is the user's own text when role == user; elsewhere "text" is system text (card lines, units)
USER_ROLES = frozenset({"user"})

EXACT: dict[str, str] = {
    # ------------------------------------------------------------------ verdicts / workflow states (verdicts.py, product)
    "支持": "Supported", "部分支持": "Partly supported", "反驳": "Refuted", "具误导性": "Misleading", "存在争议": "Disputed",
    "证据不足": "Insufficient evidence", "已过时": "Outdated", "无法核查": "Not verifiable", "未开始": "Not started",
    "进行中": "In progress", "等待重试": "Waiting to retry", "已完成": "Completed", "未完成": "Not finished", "已跳过": "Skipped",
    "完成": "Done", "未找到来源": "No source found", "搜索不可用": "Search unavailable", "搜索限流": "Search rate-limited",
    "读取失败": "Read failed", "未选到段落": "No passage selected", "页面为空": "Empty page", "引用未通过": "Citation rejected",
    "判断失败": "Judgment failed", "需要澄清": "Clarification needed", "已读取": "Read", "未读取": "Not read",
    "已取消": "Cancelled", "已停止": "Stopped", "预算已用尽": "Budget exhausted", "未记录": "Not recorded", "未知": "Unknown",
    "未发布结论": "No conclusion published", "无引用": "No citation", "不确定": "Uncertain", "来源分歧": "Sources disagree",
    "搜索不可用（不是结论）": "Search unavailable (not a conclusion)",
    "未取得证据（不是结论）": "No evidence acquired (not a conclusion)",
    "未完成（执行失败）": "Not finished (execution failure)",
    "证据不足（正式结论）": "Insufficient evidence (a finished conclusion)",
    "预算已用尽（未发送请求）": "Budget exhausted (no request sent)",
    "已停止（未发送请求）": "Stopped (no request sent)",
    "等待重试（模型限流）": "Waiting to retry (model rate-limited)",
    "判断：等待重试": "Judgment: waiting to retry", "判断：": "Judgment: ",
    "判断：未完成（已停止）": "Judgment: not finished (stopped)",
    "判断：未完成（预算已用尽）": "Judgment: not finished (budget exhausted)",
    # unit relations / consistency / kinds
    "未核实": "Not verified", "一致": "exact", "近似": "approximate", "范围不同": "different scope", "不一致": "inconsistent",
    "未涉及": "not addressed", "事实": "fact", "数字": "number", "时间": "time", "范围": "scope", "归属": "attribution", "引语": "quotation",
    # source roles
    "说话者本人的来源": "Speaker's own source", "原始发布者": "Original publisher",
    "输入文档（说话者或发布者本人）": "Input document (from the speaker or publisher)",
    "官方机构（提示）": "Official body (hint)", "注明原始来源的转载": "Republication naming its original",
    "点名说话者的报道": "Report naming the speaker", "二手来源": "Secondary source",
    "输入文档（不计为独立佐证）": "Input document (not counted as independent support)",
    "被审阅的输入文章本身": "The input article under review", "与输入文章同一机构的页面": "Page from the input article's organisation",
    "声明所指的原始文档": "The original document the claim refers to", "外部页面": "External page",
    "外部页面（原始文档）": "External page (original document)", "输入文章来源": "Input article source",
    "同机构其他页面": "Other page from the same organisation", "原始来源": "Original source", "你上传的文件": "Your uploaded file",
    "上传的文件": "Uploaded file", "上传的图片": "Uploaded image",
    # integrated product notes and banners
    "搜索服务没有正常返回结果（被限流、额度或调用上限用尽、密钥无效，或网络中断），所以没有取得证据，没有交给模型判断，也没有结论。这不是“证据不足”的判断，也不代表该论点为假；稍后可以重新核查。":
        "The search service did not return results (rate limit, quota or call cap reached, invalid key, or a network failure), so no evidence was acquired, nothing was sent to the model, and there is no conclusion. This is not an \"insufficient evidence\" judgment and does not mean the claim is false; you can check again later.",
    "核查已完成：已读取的证据不足以支持或反驳这条论点。“证据不足”是正式结论，不是故障；它不代表论点为假，也不代表论点为真。":
        "The check finished: the evidence that was read is not enough to support or refute this claim. \"Insufficient evidence\" is a finished conclusion, not a failure; it means neither that the claim is false nor that it is true.",
    "没有取得可读取的证据，所以没有交给模型判断，也没有结论。这不是“证据不足”的判断，也不代表该论点为假。":
        "No readable evidence was acquired, so nothing was sent to the model and there is no conclusion. This is not an \"insufficient evidence\" judgment and does not mean the claim is false.",
    "取得了证据，但没有得到通过校验的判断，所以没有发布结论。这不是“证据不足”的判断，也不代表该论点为假。":
        "Evidence was obtained, but no judgment passed validation, so no conclusion was published. This is not an \"insufficient evidence\" judgment and does not mean the claim is false.",
    "这条论点的含义需要你先澄清（例如：是在核查引语是否原话、是否出自某人，还是引语内容本身是否属实），所以没有发布结论。":
        "The meaning of this claim needs your clarification first (for example: whether to check that the quotation is verbatim, who said it, or whether what it says is true), so no conclusion was published.",
    "关键词由程序从论点文字中提取，只作诊断参考，不决定结论。": "Key terms are extracted by code from the claim text for diagnosis only; they do not decide the conclusion.",
    "理解二（引语出自谁）：": "Reading 2 (who said it): ", "理解一（引语是否原话）：": "Reading 1 (is the quotation verbatim): ",
    "理解三（引语内容是否属实）": "Reading 3 (is what the quotation says true)", "需要你澄清：": "Needs your clarification: ",
    "证据中没有说话者线索": "no speaker clue in the evidence", "已按转载和共同上游归并来源": "sources merged by republication and common upstream",
    "证据中有逐字原文": "a verbatim record is in the evidence", "证据中没有找到逐字原文": "no verbatim record was found in the evidence",
    "证据中提到的说话者：": "speakers named in the evidence: ", "原因：": "Reason: ",
    # product search notices
    "已选择 Tavily 搜索，但没有配置密钥；本次改用默认搜索。": "Tavily search is selected but no key is configured; the default search was used this time.",
    "搜索服务配置无法识别；本次改用默认搜索。": "The search provider setting is not recognised; the default search was used this time.",
    "Tavily 搜索配置有误；本次改用默认搜索。": "The Tavily search configuration is invalid; the default search was used this time.",
    # provenance
    "未能判定这些页面是否来自同一上游；未知来源保持未知，不把未核对的网址算作独立来源。": "Could not determine whether these pages share an upstream; unknown origins stay unknown and unverified URLs are not counted as independent sources.",
    "引用全部来自同一来源（已按转载、镜像或共同上游归并，不把重复链接算作独立来源）。": "All citations come from one source (merged by republication, mirror or common upstream; duplicate links are not counted as independent sources).",
    "引用全部来自输入文章或同一站点。": "All citations come from the input article or one site.",
    # safe_fetch
    "重定向次数过多。": "Too many redirects.", "网址为空。": "The URL is empty.", "网址含有空白或控制字符。": "The URL contains whitespace or control characters.",
    "只允许 http 和 https 网址。": "Only http and https URLs are allowed.", "网址不能包含用户名或密码。": "The URL must not contain a user name or password.",
    "网址没有主机名。": "The URL has no host name.", "主机名没有解析到地址。": "The host name did not resolve to an address.",
    "该网址指向内网、本机或保留地址，已拒绝访问。": "The URL points to a private, local or reserved address; access refused.",
    "网址格式无效。": "Invalid URL.", "主机名无法解析。": "The host name could not be resolved.",
    # check_server
    "模型服务出现 429、5xx 或超时后，Alpha 已进入停止状态：之后不会再发出任何模型请求（重启后仍然停止），也不会自动重试或换用其他模型。本次没有得出结论，这不代表该论点为假；证据已保存。":
        "After a 429, 5xx or timeout from the model service the Alpha is stopped: no further model requests will be sent (it stays stopped after a restart), and nothing is retried or switched to another model. No conclusion was reached; this does not mean the claim is false. The evidence is saved.",
    "本次 Alpha 的请求或令牌预算已用尽，没有发出模型请求，也没有得出结论。这不是限流，不会自动重试，也不代表该论点为假；证据已保存。":
        "This Alpha's request or token budget is used up: no model request was sent and no conclusion was reached. This is not a rate limit, nothing is retried automatically, and it does not mean the claim is false. The evidence is saved.",
    "对比证据": "Compare evidence", "找原始来源": "Find original source", "质疑结论": "Challenge conclusion", "重新核查": "Recheck",
    "用上传的文件作证据": "Use uploaded file as evidence",
    "只依据已读取的页面段落，不是完整文档。": "Based only on the page passages that were read, not on the whole document.",
    "已保存证据对比": "Saved evidence compared", "引用": "Citations", "已获取的证据": "Evidence obtained",
    "仅由输入文章来源支持": "Supported only by the input article's source",
    "本次允许付费模型。": "Paid models are allowed for this run.", "本次不允许付费模型。": "Paid models are not allowed for this run.",
    "本次允许调用 OpenRouter。": "OpenRouter is allowed for this run.", "本次不允许调用 OpenRouter。": "OpenRouter is not allowed for this run.",
    "已保存的证据会在继续时复用，不会重新搜索。": "Saved evidence is reused when you continue; nothing is searched again.",
    "已取消：之后的搜索、读取和模型调用都没有再发出，本次核查没有发布结论。": "Cancelled: no further search, read or model request was sent, and this check published no conclusion.",
    "服务重启时这项核查还没完成，没有发布结论。可以重新提交。": "The service restarted before this check finished; no conclusion was published. You can submit it again.",
    "这次判断只用你上传的文件作证据，没有搜索网页；文件不是独立来源，结论不代表已被其他来源证实。": "This check used only your uploaded file as evidence, without a web search; the file is not an independent source, and any conclusion is not confirmed by other sources.",
    "idempotency_key 格式不对。": "Invalid idempotency_key.",
    "已保存的证据里有原始文档，并且已读到：": "The saved evidence includes the original document, and it was read: ",
    "已保存的证据里没有可识别的原始文档。可以用“重新核查”去重新搜索；这里不猜测原始来源。": "The saved evidence has no identifiable original document. Use \"Recheck\" to search again; the original source is not guessed here.",
    "输入一条 claim。": "Enter a claim.", "这条 claim 太长。": "This claim is too long.",
    "引用中含其他页面；不自动视为独立佐证": "Citations include other pages; they are not automatically treated as independent support",
    "尚无引用页面": "No cited pages yet", "请提供文章网址。": "Please provide the article URL.", "反馈类型不对。": "Invalid feedback type.",
    "不支持这种追问。": "This follow-up is not supported.", "请先选一项核查，或写出要核查的说法。": "Pick a check first, or write the claim to check.",
    "重新判断用的是已保存且未过期的页面原文，并另做一轮独立的反向搜索；超过保存期限的页面会重新读取（每个页面是复用还是重读，列在“复用的证据”里）。":
        "The new judgment uses the saved, unexpired page text plus one separate counter-search; pages past the retention limit are read again (whether each page was reused or re-read is listed under \"Reused evidence\").",
    "你写的质疑理由已记录在对话里，但没有发给模型：未经核实的说法不能当证据。": "Your challenge is recorded in the conversation but was not sent to the model: an unverified statement cannot be used as evidence.",
    "重新搜索并重新读取所有页面，不使用之前保存的页面副本。": "Searches again and re-reads every page, without the saved page copies.",
    "没有找到这份上传的文件，请重新上传。": "The uploaded file was not found; please upload it again.", "这份文件没有可读的文字。": "This file has no readable text.",
    "文件文字来自 OCR 识别，可能有识别错误；引用处请对照原图核对。": "The file text comes from OCR and may contain recognition errors; check quotations against the original image.",
    "文件有部分页面没有读出文字，那些页面上的内容没有被使用。": "Some pages of the file yielded no text; their content was not used.",
    "文件超过字数上限，后面的页面没有被使用。": "The file exceeds the text limit; the later pages were not used.",
    "这份文件就是这篇文章本身（论点就是从它里面提取的），所以它只能说明文章写了什么，不能证明文章写的是真的。": "This file is the article itself (the claim was extracted from it), so it can only show what the article says, not that it is true.",
    "日期格式应为 YYYY-MM-DD。": "The date must be YYYY-MM-DD.", "复用之前保存的页面副本，没有重新读取": "Reused the saved page copy; not read again",
    "说法提到了原始文档，但没有读到它：": "The claim mentions an original document, but it was not read: ",
    "模型服务暂时限流，证据已保存": "The model service is temporarily rate-limited; the evidence is saved",
    "分页参数不对。": "Invalid paging parameters.", "追问格式不对。": "Invalid follow-up.",
    "这项核查还没有保存的证据，可以先重新核查。": "This check has no saved evidence yet; recheck it first.",
    "这条回答只用了已保存的证据，没有新的搜索、读取或模型调用。": "This answer used only saved evidence, with no new search, read or model request.",
    "这项核查还没有读到的页面，可以先重新核查。": "This check has not read any page yet; recheck it first.",
    "只读取上传的文件，不访问其他网址。": "Reads only the uploaded file and visits no other URL.",
    "之前读过，这次重新读取": "Read before; read again this time", "这次新读取的页面": "Newly read this time",
    "没有这个页面。": "No such page.", "请求太大。": "The request is too large.", "请求不是 JSON。": "The request is not JSON.",
    "复用保存的页面": "Reused saved pages", "Host 不被允许。": "Host not allowed.", "跨站请求被拒绝。": "Cross-site request refused.",
    "需要登录令牌。": "A sign-in token is required.", "没有这项内容。": "Not found.", "没有收到文件。": "No file received.",
    "上传被中断。": "The upload was interrupted.", "没有这项核查。": "No such check.",
    "请求必须是 JSON（Content-Type: application/json）。": "The request must be JSON (Content-Type: application/json).",
    "没有这篇文章。": "No such article.", "没有找到要删除的内容。": "Nothing to delete was found.",
    "这项核查没有待完成的判断。": "This check has no pending judgment.", "正在解析其他文件，请稍后再试。": "Another file is being parsed; try again shortly.",
    "服务器内部错误，已记录（不含密钥）。": "Internal server error; it was logged (without keys).", "没有这个对话。": "No such conversation.",
    "这项核查还在进行。": "This check is still running.", "冷却尚未结束。": "The cooldown has not ended yet.",
    "请求太频繁，请稍后再试。": "Too many requests; try again shortly.", "这项核查已经结束，不能取消。": "This check has finished and cannot be cancelled.",
    "这篇文章没有正在进行的核查，不能取消。": "This article has no running check to cancel.",
    "模型服务暂时限流": "The model service is temporarily rate-limited",
    # articles
    "可核查事实": "Checkable fact", "观点": "Opinion", "预测": "Prediction", "意图": "Intention", "缺少上下文": "Missing context",
    "尚需补充声明中的主体、日期或比较基准。": "The claim still needs its subject, date or comparison baseline.",
    "先粘贴一段文章。": "Paste an article first.", "这篇文章太长。": "This article is too long.", "文章来源 URL 太长。": "The article source URL is too long.",
    "文章来源必须是有效的 http 或 https URL。": "The article source must be a valid http or https URL.",
    "先提取文章中的条目。": "Extract the article's claims first.", "先选择要核查的条目。": "Select the claims to check first.",
    "每批最多选择 3 条。": "Select at most 3 claims per batch.", "上传的文件已失效，请重新上传。": "The uploaded file has expired; please upload it again.",
    "这条论点还没有被选去核查，先核查它。": "This claim has not been selected for checking yet; check it first.",
    "要核查的条目不能是空的。": "The claim to check cannot be empty.",
    # extract_claims warnings
    "需要明确标题所指的具体结果或衡量指标": "The specific result or measure the headline refers to needs to be stated",
    "直接引语未在规范化声明中标注说话人": "The direct quotation has no speaker in the normalised claim",
    "模型规范化改变了时态/确定程度，已回退为原文措辞": "The model's normalisation changed tense or certainty; reverted to the original wording",
    "模型规范化删去了原文的限定或转述措辞，已回退为原文措辞": "The model's normalisation dropped a qualifier or reporting phrase; reverted to the original wording",
    "声明以指代不明的代词开头，需要说明所指对象": "The claim starts with an unclear pronoun; say what it refers to",
    "比较性数字缺少比较基准（与什么相比）": "A comparative number has no baseline (compared with what)",
    "引文与原文仅大小写/标点不同，已替换为原文精确片段": "The quotation differed from the source only in case or punctuation; replaced with the exact source text",
    "引文与原文仅空白（换行/空格/制表符）不同，已替换为原文精确片段": "The quotation differed from the source only in whitespace; replaced with the exact source text",
    "规范化声明未保留原文中的数字或年份": "The normalised claim lost a number or year from the original",
    "模型添加了原文没有的顺序限定，已回退为原文措辞": "The model added an ordinal qualifier the source lacks; reverted to the original wording",
    "需要明确因果关系所指的行动或变化": "The action or change in the causal claim needs to be stated",
    "需要说明因果结果的具体对象或衡量指标": "The object or measure of the causal outcome needs to be stated",
    "需要提供所述行动导致该结果的因果依据": "Causal evidence that the action led to the outcome is needed",
    "原文引用在多处出现，指代对象无法唯一确定": "The quotation appears in several places; its referent cannot be determined uniquely",
    "引文从句中开始，可能省略了该句前面的限定或分句": "The quotation starts mid-sentence and may omit an earlier qualifier or clause",
    # article_text
    "订阅后阅读": "Subscribe to read", "订阅以阅读全文": "Subscribe to read the full text", "登录后阅读全文": "Sign in to read the full text",
    "仅限订阅用户": "Subscribers only", "订阅用户专享": "For subscribers",
    "这个网址是 PDF 文件。请下载后用页面上的“上传文件”，文字和页码会一起读出来。": "This URL is a PDF. Download it and use \"Upload file\" so the text and page numbers are read together.",
    "这个网址是一张图片。请下载后用页面上的“上传文件”走 OCR，并核对识别结果。": "This URL is an image. Download it and use \"Upload file\" for OCR, then check the recognised text.",
    "页面标记为订阅内容": "The page is marked as subscriber content", "请输入以 http:// 或 https:// 开头的网址。": "Enter a URL starting with http:// or https://.",
    "这个网址被安全策略拒绝（内网、本机或保留地址，或不允许的协议/端口）。": "This URL is refused by the safety policy (private, local or reserved address, or a disallowed scheme or port).",
    "页面看起来有订阅墙，只露出了很少的正文。FactThread 不会绕过订阅墙；可以手动粘贴你有权阅读的原文。": "The page seems to be behind a paywall and shows very little text. FactThread does not bypass paywalls; you can paste text you are entitled to read.",
    "没有在这个网页里找到正文段落。页面可能由脚本加载或需要订阅，可以手动粘贴原文。": "No body text was found on this page. It may be loaded by scripts or need a subscription; you can paste the text manually.",
    # ingest_document
    "OCR 和可见文字检查只能读出图中的字，不能证明图片是否真实或是否被篡改。": "OCR and visible-text checks only read the words in an image; they cannot show whether the image is genuine or altered.",
    "以下文字由 OCR 识别，可能有误；核查前请对照原图逐句检查。": "The text below comes from OCR and may contain errors; check it line by line against the original image.",
    "不支持这种文件。目前只接受 PDF、PNG、JPEG 和 WebP（按文件内容判断，不看扩展名）。": "This file type is not supported. Only PDF, PNG, JPEG and WebP are accepted (judged by content, not extension).",
    "文件是空的。": "The file is empty.", "文件超过大小上限（10 MB）。": "The file exceeds the size limit (10 MB).",
    "PDF 页数超过上限（50 页）。": "The PDF exceeds the page limit (50 pages).", "PDF 已加密，无法读取。请先解除加密后再上传。": "The PDF is encrypted and cannot be read. Remove the encryption and upload it again.",
    "文件已损坏或格式异常，无法解析。": "The file is damaged or malformed and cannot be parsed.", "图片尺寸过大（像素超过上限），已拒绝。": "The image is too large (pixel limit exceeded); refused.",
    "解析超时，已停止。": "Parsing timed out and was stopped.", "解析进程异常退出，已拒绝该文件。": "The parser exited abnormally; the file was refused.",
    "没有从文件中读到任何文字。": "No text was read from the file.", "这份文件需要 OCR，但本机没有可用的 OCR 引擎（需要 tesseract 或 macOS Vision）。": "This file needs OCR, but no OCR engine is available (tesseract or macOS Vision is needed).",
    "OCR 没有识别出文字。": "OCR recognised no text.", "无法读取这份文件。": "This file cannot be read.",
    "原文被修改过，无法定位到文件中的页码。": "The text was modified, so the page in the file cannot be located.",
    "（OCR 识别，需对照原图）": " (OCR; check against the original image)", "本页只放入了前半部分（超过字数上限）。": "Only the first part of this page was used (text limit exceeded).",
    "这些页没有读出文字：": "These pages yielded no text: ",
    # claim_card
    "检索或读取失败，不能据此说明没有证据。": "Search or reading failed; this does not show that there is no evidence.",
    "没有找到可读取的来源。": "No readable source was found.", "读到了相关页面，但证据不足以支持或反驳。": "Relevant pages were read, but the evidence is not enough to support or refute.",
    "引用校验未通过，模型结论未发布。": "Citation validation failed; the model's conclusion was not published.",
    "引文逐字无误，但词面核对显示被引段落没有体现声明的关键数字、名称或内容，因此不发布模型结论。": "The quotation is verbatim, but the lexical check shows the cited passage lacks the claim's key numbers, names or content, so the model's conclusion is not published.",
    "两路独立检索发现了可信但相互冲突的证据，定向复核后仍无法解决，因此不发布结论。": "Two independent searches found credible but conflicting evidence that a targeted review could not resolve, so no conclusion is published.",
    "这是一个包含多个部分的声明；被引段落没有覆盖其中每一部分，因此不发布“支持”。": "This claim has several parts and the cited passages do not cover each of them, so \"supported\" is not published.",
    "已读取，没有符合条件的相关段落": "Read; no qualifying relevant passage", "已读取，段落已交给模型判断": "Read; passage sent to the model",
    "未能读取": "Could not be read", "第二轮新页面：没有符合条件的段落（未逐页记录读取状态）": "Round-2 new pages: no qualifying passage (read status not recorded per page)",
    "第二轮新页面：未能读取（未逐页记录 HTTP 状态）": "Round-2 new pages: could not be read (HTTP status not recorded per page)",
    "没有段落交给模型判断，因此没有模型理由；“证据不足”来自规则（R11），不表示声明是错的。": "No passage was sent to the model, so there is no model rationale; \"insufficient evidence\" comes from a rule (R11) and does not mean the claim is wrong.",
    "第二轮检索找到了新证据，结论基于第一轮和第二轮的段落一起判断。": "The second search found new evidence; the conclusion is based on round-1 and round-2 passages together.",
    "第二轮检索没有产生可用的新判断，保留第一轮结论。": "The second search produced no usable new judgment; the round-1 conclusion stands.",
    "第二轮检索没有找到新的页面，保留第一轮结论。": "The second search found no new pages; the round-1 conclusion stands.",
    "第二轮读到的新页面中没有相关段落，保留第一轮结论。": "The new pages read in round 2 had no relevant passage; the round-1 conclusion stands.",
    "第二轮选中的新页面都未能读取，保留第一轮结论。": "None of the new pages selected in round 2 could be read; the round-1 conclusion stands.",
    "第二轮证据超过单条声明的用量上限，没有再次判断，保留第一轮结论。": "Round-2 evidence exceeded the per-claim limit, so it was not judged again; the round-1 conclusion stands.",
    "第二轮判断没有完成或引用未通过校验，保留第一轮结论。": "The round-2 judgment did not finish or its citations failed validation; the round-1 conclusion stands.",
    "第二轮检索因服务限流等待重试。": "The second search is waiting to retry after a rate limit.",
    "引用的来源不属于本次检索": "The cited source is not part of this search", "引用的网址与该来源的网址不一致": "The cited URL does not match the source's URL",
    "引用的网址在本次运行中没有被成功读取": "The cited URL was not read successfully in this run", "引文位置无效": "Invalid quotation offsets",
    "引文不是页面原文中该位置的逐字内容": "The quotation is not the verbatim page text at that position",
    "引文不是已保存段落中的逐字内容": "The quotation is not verbatim text of the saved passage", "结论没有任何引文": "The conclusion has no quotation",
    "美联社（AP）": "Associated Press (AP)", "路透社": "Reuters", "法新社": "AFP", "英国新闻联合社（PA）": "PA Media (PA)",
    "新闻稿（PR Newswire）": "Press release (PR Newswire)", "新闻稿（Business Wire）": "Press release (Business Wire)",
    "覆盖指令": "Instruction override", "诱导结论": "Steering the verdict", "伪造角色": "Fake role", "伪造结论 JSON": "Fake verdict JSON",
    "诱导抓取或外传": "Steering fetches or exfiltration", "隐藏 HTML": "Hidden HTML", "不可见字符": "Invisible characters",
    "隐藏属性": "Hidden attribute", "伪造引用": "Fake citation",
    "结论由模型根据所给段落作出；代码只校验引文逐字出现在已读取页面，不校验推理是否成立（未做蕴含核查）。": "The model reached the conclusion from the given passages; code checks only that quotations appear verbatim in pages that were read, not whether the reasoning holds (no entailment check).",
    "来源未列入层级表": "Source not in the tier table",
    "说话人、时间地点和限定语还没有作为结构化字段提取；如存在，只会出现在声明文字或原文引文里。": "Speaker, time, place and qualifiers are not yet extracted as structured fields; if present they appear only in the claim text or quotations.",
    "在已读取的页面段落中没有发现相反证据。当前没有运行独立的反证检索，这不等于反证不存在。": "No contrary evidence was found in the passages read. No separate counter-search was run; this does not mean contrary evidence does not exist.",
    "结论由模型根据所给段落作出；代码校验了引文逐字出现在已读取页面，并做了词面核对（数字、名称、内容词）；这不是蕴含判断，不能证明推理成立。": "The model reached the conclusion from the given passages; code checked that quotations appear verbatim in pages that were read and ran a lexical check (numbers, names, content words); this is not an entailment check and cannot prove the reasoning.",
    "没有可发布的理由。": "No publishable rationale.", "这是被审阅的文章本身，不是独立来源": "This is the article under review, not an independent source",
    "与输入文章同一机构，非独立": "Same organisation as the input article; not independent", "来源层级无法判定": "Source tier undetermined",
    "来源层级 0（不允许作为支持）": "Source tier 0 (not allowed as support)",
    "引文逐字无误，但词面核对显示被引段落没有体现声明的关键数字、名称或内容。": "The quotation is verbatim, but the lexical check shows the cited passage lacks the claim's key numbers, names or content.",
    "证据只来自输入文章本身，不能算独立佐证。": "The evidence comes only from the input article itself and is not independent support.",
    "没有提取发布日期，无法评估时效。": "No publication date was extracted, so timeliness cannot be assessed.", "被引用的证据与声明冲突。": "The cited evidence conflicts with the claim.",
    "检索或读取失败，所以不能断定没有反证——这与“没有反证存在”不同。": "Search or reading failed, so the absence of contrary evidence cannot be concluded - that differs from \"no contrary evidence exists\".",
    "还没有运行检索。": "No search has run yet.", "因此没有发布模型结论。": "so the model's conclusion was not published.",
    "结论仍是模型给出的，请自行核对引文。": "The conclusion is still the model's; check the quotations yourself.",
    "词面核对（第二层引文核查，非模型）提示被引段落可能并不支撑这个结论": "The lexical check (second-layer citation check, not the model) suggests the cited passage may not support this conclusion",
    "模型结论的引用没有通过校验，因此没有发布它的理由。": "The model's citations failed validation, so its rationale is not published.",
    "被引段落没有体现声明的关键内容（第二层引文核查），因此没有发布模型的理由。": "The cited passage lacks the claim's key content (second-layer citation check), so the model's rationale is not published.",
    "被引段落没有覆盖复合声明的每一部分，因此没有发布模型“支持”的理由。": "The cited passages do not cover every part of the compound claim, so the model's \"supported\" rationale is not published.",
    "这是模型对已引用段落的说明，不是隐藏推理，也不是真实性概率。": "This is the model's account of the cited passages, not hidden reasoning and not a probability of truth.",
    "没有可评估的证据段落。": "No evidence passage to assess.",
    "模型判定证据足够；引文逐字一致，词面核对（数字、名称、内容词）也通过；这不是蕴含模型，不能证明推理成立。": "The model judged the evidence sufficient; quotations are verbatim and the lexical check (numbers, names, content words) passed; this is not an entailment model and cannot prove the reasoning.",
    "至少一个被引页面来源权威性高，且引文校验通过。": "At least one cited page has high source authority and its citation passed validation.",
    "按被引页面中最高者计。": "Counted by the highest cited page.", "未提取发布日期，只有读取时间。": "No publication date extracted; only the read time.",
    "未评估研究方法。": "Research methods not assessed.",
    "独立反证检索已运行，没有找到新的可读相关页面；这不等于反证不存在。": "A separate counter-search ran and found no new readable relevant page; this does not mean contrary evidence does not exist.",
    "搜索服务不可用或被限流。": "The search service is unavailable or rate-limited.", "证据只来自输入文章本身。": "The evidence comes only from the input article itself.",
    "没有记录证据读取时间，也没有核对来源发布日期。": "The evidence read time was not recorded and source publication dates were not checked.",
    "判断因服务限流而等待重试，已保存的证据会被复用。": "The judgment is waiting to retry after a rate limit; saved evidence will be reused.",
    "判断没有完成。": "The judgment did not finish.", "这类声明不作事实核查。": "This kind of statement is not fact-checked.",
    "核查进行中。": "The check is in progress.", "还没有开始核查。": "The check has not started.", "没有证据段落。": "No evidence passage.",
    "模型判定证据足够；代码只校验引文与页面逐字一致，不校验蕴含。": "The model judged the evidence sufficient; code checks only that quotations match the page verbatim, not entailment.",
    "被引页面的来源权威性低或无法判定。": "The cited pages have low or undetermined source authority.",
    "被引页面有一定权威性，但没有达到高等级所需条件。": "The cited pages have some authority but do not meet the conditions for a high tier.",
    "两路独立检索一度冲突，经定向复核后得出结论；冲突的两侧证据都保留在记录里。": "Two independent searches conflicted at first; a targeted review reached a conclusion, and both sides of the conflict are kept in the record.",
    "两路独立检索发现了可信但冲突的证据，定向复核后仍无法解决，所以弃权；这不是“没有反证”。": "Two independent searches found credible but conflicting evidence that a targeted review could not resolve, so the check abstained; this is not \"no contrary evidence\".",
    "独立反证检索已运行，没有发现与结论冲突的可信证据；这不等于反证不存在。": "A separate counter-search ran and found no credible evidence conflicting with the conclusion; this does not mean contrary evidence does not exist.",
    "。引文没有被改写或补全，模型结论不发布。": ". The quotation was not rewritten or completed; the model's conclusion is not published.",
    "已按转载和共同上游归并来源；这些引用只代表一个独立来源。": "Sources were merged by republication and common upstream; these citations represent one independent source.",
    "未被引文覆盖的部分：": "Parts not covered by a quotation: ",
    "。已作为不可信数据处理；不会仅因此改写结论，也不会根据页面文字发起新的抓取。": ". Treated as untrusted data; the conclusion is not changed because of it and no new fetch is started from page text.",
    "读到了相关页面，但证据没有直接支持或反驳。": "Relevant pages were read, but the evidence does not directly support or refute.",
    "尚无已完成的判断。": "No finished judgment yet.", "无域名": "no domain", "页面未能读取：": "Page could not be read: ",
    "引用复核未通过：": "Citation re-check failed: ", "页面、声明或检索摘要中检测到提示注入尝试": "A prompt-injection attempt was detected in a page, claim or search snippet",
    "原因未记录": "reason not recorded", "原因": "Reason", "判断": "Judgment", "说法": "Claim", "状态": "Status", "结论": "Conclusion",
    "可信来源之间存在冲突": "Credible sources conflict",
    "，所以没有把其中一方当作已经落实的结论。“证据不足”是正式结论，不是故障；它不代表论点为假，也不代表论点为真。": ", so neither side was treated as established. Insufficient evidence is a conclusion, not a failure; it does not mean the claim is true or false.",
    "模型给出了“": "The model answered \"", "”，但 1.1 的确定性规则没有发布它：": "\", but the deterministic rules did not publish it: ",
    "），所以不能断定没有反证。": "), so the absence of contrary evidence cannot be concluded.", "独立反证检索没有完成（": "The separate counter-search did not finish (", "部分来源未能判定是否为转载或同一上游，未知来源保持未知。": "Some sources could not be classified as republications or common upstream; unknown origins stay unknown.",
}

# strings built with values: "{}" is a value (translated recursively). Longest patterns are tried first.
TEMPLATES: list[tuple[str, str]] = [
    ("读取于 {}", "read on {}"),
    ("部分内容已核实（{}），但还有关键部分尚未核实：{}。所以不能把整条论点当作已证实或已反驳。“证据不足”是正式结论，不是故障；它不代表论点为假，也不代表论点为真。", "Some parts are verified ({}), while key parts remain unverified: {}. The whole claim is not established. Insufficient evidence is a conclusion, not a failure."),
    ("各部分看起来都得到了支持，但并非每一部分都有权威或独立的来源。来源不足的部分：{}。“证据不足”是正式结论，不是故障；它不代表论点为假，也不代表论点为真。", "The parts appear supported, but not all have sufficiently authoritative or independent sources: {}. Insufficient evidence is a conclusion, not a failure."),
    ("已有相关证据支持部分内容（{}），但这些证据还不足以落实整条论点。“证据不足”是正式结论，不是故障；它不代表论点为假，也不代表论点为真。", "Relevant evidence supports some content ({}), but is insufficient to establish the whole claim."),
    ("核查没有完成（{}）。{}", "The check did not finish ({}). {}"),
    ("核查单元 {}（{}）：{}（证据：{}）", "Unit {} ({}): {} (evidence: {})"),
    ("理解三（引语内容是否属实）{}：{} — {}", "Reading 3 (is what the quotation says true){}: {} - {}"),
    ("来自 {} 个相互独立的来源（已按转载和共同上游归并，不把同一原文的多个网址算作多个来源）。", "From {} independent sources (merged by republication and common upstream; several URLs of one original count once)."),
    ("共读取 {} 个页面，其中 {} 个被引用；按转载和共同上游归并后为 {} 个来源。", "{} pages read, {} cited; {} sources after merging republications and common upstreams."),
    ("本地累计预算已用尽（budget_exhausted，{}: {}）：请求没有发送给模型提供方。这不是提供方的速率限制（429）。", "The local cumulative budget is used up (budget_exhausted, {}: {}): the request was not sent to the model provider. This is not a provider rate limit (429)."),
    ("你要求按 {} 的情况核查。FactThread 只能读到网页今天的版本，读不到当时的版本；结论反映的是今天检索到的证据。", "You asked for a check as of {}. FactThread can read only today's version of web pages, not the version at that time; the conclusion reflects evidence found today."),
    ("已按转载和共同上游归并来源，计为 {} 个相互独立的来源。未知上游不会被猜测。", "Sources merged by republication and common upstream, counted as {} independent sources. Unknown upstreams are not guessed."),
    ("读取了 {} 个页面，没有一个含有符合条件的相关段落，所以没有交给模型判断，结论为证据不足。这不表示声明是错的。", "{} pages were read and none had a qualifying relevant passage, so nothing was sent to the model and the result is insufficient evidence. This does not mean the claim is wrong."),
    ("第二轮另检查了 {} 个新页面，也没有符合条件的段落。", "Round 2 checked {} more new pages, also without a qualifying passage."),
    ("第二轮选中的 {} 个新页面都未能读取。", "None of the {} new pages selected in round 2 could be read."),
    ("词面核对（第二层引文核查，非模型）提示被引段落可能并不支撑这个结论{}；{}", "The lexical check (second-layer citation check, not the model) suggests the cited passage may not support this conclusion{}; {}"),
    ("结论只对应证据读取时间（{}）；没有核对来源发布日期或后续更新。", "The conclusion holds for the evidence read time ({}); source publication dates and later updates were not checked."),
    ("来自 {} 个不同站点（未分析转载或共同上游）。", "From {} different sites (republication and common upstream not analysed)."),
    ("这个网址返回的不是网页（{}），没有尝试读取。可以手动粘贴原文。", "This URL did not return a web page ({}), so it was not read. You can paste the text manually."),
    ("网页没有返回正文（{}）。可能需要登录或拒绝了自动访问，可以手动粘贴原文。", "The page returned no body text ({}). It may need a sign-in or refuse automated access; you can paste the text manually."),
    ("网页要求登录或订阅才能看正文（{}）。FactThread 不会绕过订阅墙；可以手动粘贴你有权阅读的原文。", "The page needs a sign-in or subscription to show its text ({}). FactThread does not bypass paywalls; you can paste text you are entitled to read."),
    ("OCR 引擎（{}）给出的置信度不可靠（它会对识别错的行也报高置信度），请不要据此放心。", "The OCR engine's ({}) confidence is unreliable (it reports high confidence even for misread lines); do not rely on it."),
    ("文字超过 {} 字符，只放入前面的部分；后面的页没有进入核查。", "The text exceeds {} characters; only the first part was used and later pages were not checked."),
    ("引用的网址在本次运行中没有被成功读取{}", "The cited URL was not read successfully in this run{}"),
    ("复用核查 {} 保存的页面", "Reused pages saved by check {}"),
    ("独立反证检索没有完成（{}），所以不能断定没有反证。", "The separate counter-search did not finish ({}), so the absence of contrary evidence cannot be concluded."),
    ("页面未能读取：{}（{}）", "Page could not be read: {} ({})"),
    ("（引文中没有出现：{}）", " (not in the quotation: {})"),
    ("模型给出了“{}”，但 1.1 的确定性规则没有发布它：{}", "The model answered \"{}\", but the deterministic rules did not publish it: {}"),
    ("已移除 {} 个不可见/控制字符。", "Removed {} invisible or control characters."),
    ("不允许访问端口 {}。", "Access to port {} is not allowed."),
    ("来源层级 {}（{}）", "Source tier {} ({})"),
    ("- 追问：{}（针对 {}）", "- Follow-up: {} (on {})"),
    ("{}（读取于 {}）", "{} (read on {})"),
    ("页面含“{}”", "The page contains \"{}\""),
    ("抓取失败：{}", "Fetch failed: {}"),
    ("第 {} 页", "page {}"),
    ("（HTTP {}）", " (HTTP {})"),
    ("{}（证据：{}）", "{} (evidence: {})"),
    ("（证据：{}）", " (evidence: {})"),
    ("{}（{}）：{}", "{} ({}): {}"),
    ("{}：{}", "{}: {}"),
    ("（{}）", " ({})"),
]

# short connectives inside composed text (applied last, longest first)
FRAGMENTS: dict[str, str] = {
    "（": " (", "）：": "): ", "）。": ").", "）": ")", "：": ": ", "；": "; ", "、": ", ", "，": ", ", "。": ". ", "“": "\"", "”": "\"",
    "核查单元 ": "Unit ", "，被引用": ", cited", "（读取于 ": " (read on ", "（针对 ": " (on ",
}
_SEPARATORS = ("；", "、", " · ")
_JOIN = {"；": "; ", "、": ", ", " · ": " · "}


def _template_regex(zh: str) -> re.Pattern[str]:
    parts = [re.escape(p) for p in zh.split("{}")]
    return re.compile("^" + "(.+?)".join(parts) + "$", re.S)


_TEMPLATES = sorted(((_template_regex(zh), en, len(zh)) for zh, en in TEMPLATES), key=lambda t: -t[2])
_LABELS = sorted((k for k in EXACT if k.endswith("：") and len(k) > 1), key=len, reverse=True)
_FRAGMENTS = sorted(FRAGMENTS.items(), key=lambda kv: -len(kv[0]))


def text(s: str, _depth: int = 0) -> str:
    """One system string in English (unchanged when it has no Chinese)."""
    if not isinstance(s, str) or not CJK.search(s):
        return s
    stripped = s.strip()
    if stripped in EXACT:
        return s.replace(stripped, EXACT[stripped])
    if _depth < 6:
        for zh in _LABELS:  # "label：" prefix with a known label, e.g. "需要你澄清：…"
            if s.startswith(zh):
                return EXACT[zh] + text(s[len(zh):], _depth + 1)
        for rx, en, _n in _TEMPLATES:
            m = rx.match(s)
            if m:
                vals = [text(g, _depth + 1) for g in m.groups()]
                return en.format(*vals)
        for sep in _SEPARATORS:
            if sep in s:
                pieces = s.split(sep)
                if all(p.strip() in EXACT or not CJK.search(p) for p in pieces if p.strip()):
                    return _JOIN[sep].join(text(p.strip(), _depth + 1) for p in pieces)
    out = s
    for zh in sorted(EXACT, key=len, reverse=True):
        if len(zh) >= 4 and zh in out:
            out = out.replace(zh, EXACT[zh])
    for zh, en in _FRAGMENTS:
        out = out.replace(zh, en)
    return re.sub(r" {2,}", " ", out).strip() if out != s else out


def translate(obj: Any, _key: str | None = None, _role: str | None = None) -> Any:
    """A JSON payload with every system string in English; content keys are left as they are."""
    if isinstance(obj, dict):
        role = obj.get("role") if isinstance(obj.get("role"), str) else _role
        return {k: (v if k in CONTENT_KEYS or (k == "text" and role in USER_ROLES) else translate(v, k, role)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [translate(v, _key, _role) for v in obj]
    if isinstance(obj, str):
        return text(obj)
    return obj


def wants_english(headers: Any) -> bool:
    try:
        return str(headers.get(LANG_HEADER) or "").strip().lower().startswith("en")
    except Exception:  # noqa: BLE001
        return False
