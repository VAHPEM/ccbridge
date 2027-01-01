# -*- coding: utf-8 -*-
"""A pane's turn may not end with a question for Ve in plain text: the detector (`termhook.plain_question`, Vietnamese
and English, precision first) and the Stop hook's block decision. Every message here is synthetic (the first one is the
message Ve reported)."""
import json
import os
import shutil
import subprocess
import sys
import time
import unicodedata
import unittest
from unittest import mock

from term_helpers import TermBase

from ccbridge import termhook

HOOK = termhook.__file__
REPORTED = ("GhidraMCP vẫn chờ bạn chọn:\n- (a) tắt Mast cho riêng task này (mình đề xuất)\n- (b) bạn tự duyệt từng lệnh\n"
            "- (c) bỏ lần chạy thật, ghi 'chưa kiểm chứng'")

ASKS = {
    "reported": REPORTED,
    "reported, blank lines between": REPORTED.replace("\n", "\n\n"),
    "reported, decomposed unicode": unicodedata.normalize("NFD", REPORTED),
    "reported, after a long report": "## Kết quả\n\n- xong A\n- xong B\n\nTests pass.\n\n" + REPORTED,
    "en ends with ?": "Done.\n\nShould I also push it?**",
    "vi ends with ?": "Đã xong.\n\nMình merge luôn nhé?",
    "full-width ?": "Đã xong.\n\nMerge luôn？",
    "question, then a remark": "Bạn muốn mình merge luôn không? Mình đề xuất có, vì test đã qua.",
    "question, then options": "Which database do you want?\n\n1. SQLite (recommended)\n2. Postgres",
    "question, then the recommendation": "Do you want me to drop the old table?\n\nI recommend keeping it for a week.",
    "vi no mark": "Mình giữ bản cũ thêm một tuần, đồng ý không",
    "vi options before": "1. Giữ bản cũ\n2. Xoá luôn\n\nBạn chọn giúp mình.",
    "vi inline alternatives": "Phần còn lại: bạn muốn giữ bản cũ hay xoá luôn.",
    "vi approval": "Mọi thứ đã sẵn sàng. Mình đang chờ bạn duyệt để merge.",
    "vi tell me": "Có hai cách, A nhanh hơn, B sạch hơn. Cho mình biết bạn chọn cách nào.",
    "vi up to you": "A nhanh hơn, B sạch hơn. Tuỳ bạn quyết.",
    "vi heading + list": "### Cần bạn quyết định\n- Xoá bảng cũ\n- Giữ bảng cũ",
    "en your call": "Option A is faster, option B is cleaner. Your call.",
    "en let me know": "I can split the file or keep it. Let me know which you prefer.",
    "en pick": "Two ways forward:\n\n- (a) rewrite it\n- (b) patch it\n\nPick one and I'll start.",
    "en weak cue + list": "You can choose between:\n1. rewrite it\n2. patch it",
    "en waiting": "The release is ready; I'm waiting for your approval.",
    "en please confirm": "I will delete 3 branches. Please confirm.",
    "vi task then choice": "Còn một việc chờ bạn: chọn tên cho repo mới (alpha hoặc beta).",
    "vi which way": "**A.** viết lại\n**B.** vá\n\nMình nghiêng về A. Bạn chọn hướng nào để mình chạy.",
    "vi ok then": "Mình chưa dám xoá. Bạn OK thì mình xoá.",
    "vi answer with": "Trả lời a, b hoặc c là mình chạy tiếp.",
    "en from you": "I need a decision from you:\n- keep the old API\n- remove it",
    "en how": "How would you like to proceed:\n1. merge now\n2. wait",
    "en reply with": "Reply with A or B and I'll continue.",
    "en say": 'Say "go" and I\'ll start the merge.',
    "vi list of decisions": "Xong hết. Còn 2 việc cần bạn:\n\n1. Duyệt xoá nhánh cũ\n2. Chọn cổng: 8765 hay 9000",
    "en list of decisions": "Two things need you:\n- approve the delete\n- pick a port",
    "en wrapped line": "The release is ready and I am waiting for\nyour decision on the two names.",
}
SILENT = {
    "empty": "", "blank": " \n\n ",
    "report": "Đã xong.\n\n- sửa termhook\n- thêm test\n\nTất cả test qua.",
    "rhetorical, then report": "Is it ok? Yes.\n\nAll tests pass.",
    "rhetorical in the last paragraph": "Why did it fail? The cache was stale, so the old file was served.",
    "rhetorical vi": "Vì sao hỏng? Cache cũ nên trang trả về file cũ.",
    "answered vi": "Có sửa được không? Có, và đã merge.",
    "repeats Ve's question": "Bạn hỏi vì sao bảng trống? Do cache cũ, mình đã sửa.",
    "next steps": "Xong P1.\n\nBước tiếp theo:\n1. Chạy test\n2. Merge\n3. Viết tài liệu",
    "next steps en": "P1 is done.\n\nNext steps:\n- run the suite\n- merge or rebase\n- write the docs",
    "a choice already made": "Đã chọn phương án B:\n- nhanh hơn\n- ít code hơn",
    "Ve chose": "Bạn đã chọn B, nên mình làm:\n- đổi hook\n- thêm test",
    "en chose": "I picked option B, as you decided:\n- faster\n- less code",
    "no need to decide": "Mọi thứ đã merge, không cần bạn duyệt gì thêm.",
    "nothing waits": "All merged; nothing is waiting for your approval.",
    "conditional": "Nếu bạn muốn đổi màu hoặc cỡ chữ, sửa trong config.",
    "conditional en": "If you want to change the port or the host, edit config.json.",
    "which clause": "I fixed the parser, which broke on tabs or spaces.",
    "courtesy": "Done. Let me know if anything looks off.",
    "code block": "Đã thêm câu hỏi mẫu:\n\n```\nDo you want to continue?\n```",
    "code block, unclosed": "Ví dụ:\n\n```sh\nread -p 'bạn chọn gì?'",
    "longer fence": "Example:\n\n````md\n```\nx\n```\nWhich one do you want?\n````\n\nMerged.",
    "inline code": "The regex now ends with `foo?`",
    "inline code cue": "Nút mới ghi `chờ bạn chọn` khi có câu hỏi.",
    "url": "Xem http://127.0.0.1:8765/?run=1&you=2 để biết thêm.",
    "quoted": 'The dialog now says "Do you want to continue?"',
    "quoted curly": "Hộp thoại ghi “Bạn có muốn xoá không?” như yêu cầu.",
    "block quote": "Lời của người dùng:\n\n> bạn muốn A hay B?\n\nĐã ghi lại.",
    "table": "Kết quả:\n\n| câu | nhãn |\n|---|---|\n| Do you want it? | hỏi |",
    "a feature to choose": "Trang giờ cho phép bạn chọn repo hoặc pane.",
    "a feature to choose en": "The menu now lets you pick a model or an effort level.",
    "a worker's question": "Worker hỏi có nên xoá bảng không? Mình đã trả lời: không.",
    "waits for a worker": "Đang chờ worker chọn cách và chạy test.",
    "a request, no choice": "Việc của bạn: chạy `git push` khi tiện.",
    "usage steps": "Cách dùng:\n1. mở trang\n2. chọn pane\n3. bấm Start",
    "names the phrase": "Thay đổi:\n- hook chặn câu hỏi dạng chờ bạn chọn\n- thêm test",
    "a list of chores": "Còn 2 việc cần bạn:\n- chạy git push\n- khởi động lại board",
    "question long before the end": "Do you want A or B?\n\nYou said A.\n\nI did A.\n\nAll tests pass.",
}


# a need that is negated, or that comes only later
NOT_NOW = {
    "en nothing yet": "I'm waiting for the two runs; nothing needs your decision yet.",
    "en nothing, far": "Nothing in the remaining list of small clean-up jobs needs your decision.",
    "en none": "Three runs are active. None of them needs your approval.",
    "en no decision": "Both runs continue. No decision needed from you.",
    "en field": "Needs your decision: nothing so far.",
    "en heading": "### Waiting for your decision\n- none",
    "vi nothing yet": "Đang chờ hai lượt chạy. Chưa có việc nào cần bạn quyết.",
    "vi nothing to do": "Hai lượt còn chạy, chưa cần bạn duyệt gì; bạn chưa cần làm gì.",
    "vi none left": "Không còn mục nào trong danh sách dọn dẹp tuần này chờ bạn duyệt.",
    "vi field": "Việc cần bạn quyết: chưa có.",
    "vi heading": "### Cần bạn quyết định\n\nKhông có.",
    "en future then": "When the numbers arrive I will compare them and then ask for a decision from you.",
    "en future choose": "When the numbers arrive I'll compare the two parsers and then ask you to choose one or the other.",
    "en future need": "Once the benchmark ends, I'll need your decision on the cache size.",
    "en future after": "I'll need your approval when the benchmark ends.",
    "vi future then": "Khi có số đo, mình so hai bộ phân tích rồi xin bạn chọn cỡ cache.",
    "vi future will": "Khi đo xong mình sẽ tổng hợp, sau đó nhờ bạn chọn A hoặc B.",
    "vi future wait": "Đợi đo xong mình mới cần bạn duyệt.",
    "vi future after": "Mình sẽ cần bạn chọn khi có số đo.",
}
# the words of a negation or a "later" near a need that is there now
STILL_ASKS = {
    "vi not merged because": "Mình chưa merge vì cần bạn duyệt.",
    "en not merged because": "It is not merged because it needs your approval.",
    "vi looked, then choose": "Bạn xem hai bản rồi chọn giúp mình.",
    "en look, then tell": "Open both pages, then tell me which you prefer.",
    "en will wait": "I'll wait for your approval before the merge.",
    "vi will wait": "Mình sẽ chờ bạn duyệt trước khi merge.",
    "en confirm nothing": "Please confirm nothing else uses the old table.",
    "one thing does": "Nothing else is open. The port needs your decision.",
}
ASKS_NOW = {
    "en as soon as": "The decoder check can run as soon as you choose a, b or c.",
    "vi khi": "Lượt kiểm tra bộ giải mã chạy được ngay khi bạn chọn a, b hay c.",
    "vi khi, ready, not last": "Xong hai việc.\n\n- Bộ giải mã: đã sẵn sàng, chạy khi bạn chọn (a), (b) hoặc (c).\n- Tài liệu: xong.",
    "en between": "The tests will run once you choose between a and b.",
    "en bold labels": "The check starts once you pick **a** or **b**.",
    "en one of": "The check starts once you pick one of the three options above.",
    "en once you approve": "Everything is ready. I'll merge once you approve.",
    "vi once you approve": "Mọi thứ sẵn sàng. Mình sẽ merge khi bạn duyệt.",
    "en paused": "The check is paused until you decide.",
    "en send the rest": "Your message stops in the middle of a word. Please send the rest of it.",
    "en paste": "The log is missing here. Paste the last lines and I'll look.",
    "vi send the rest": "Tin nhắn bị cắt giữa chừng. Bạn gửi lại phần còn thiếu giúp tôi nhé.",
    "vi please send": "Mình không thấy tệp nào. Vui lòng gửi lại đường dẫn.",
    "vi may I have": "Cho mình xin đường dẫn tới tệp cấu hình.",
    "en bold question item": "Next steps:\n\n1. **Add a cache for the parser?** I suggest doing it first; it halves the load time. Say go "
                             "and I start.\n2. Write the docs.\n3. Run the suite.",
    "en bold question, proposal only": "Next:\n1. **Split the parser file?** It is long. I recommend it.\n2. Write the docs.",
    "vi bold question item": "Bước tiếp theo:\n\n1. **Thêm cache cho bộ phân tích?** Mình đề xuất làm trước, vì trang tải chậm.\n"
                             "2. Viết tài liệu.\n3. Chạy test.",
}
REPORTS_NOW = {
    "feature when you pick": "The list now reloads when you pick a repo or a pane.",
    "feature, I changed it": "I changed the page so that it reloads once you pick a repo.",
    "feature vi": "Mình sửa để trang tải lại khi bạn chọn repo.",
    "feature while": "Fixed: the badge stays on while a dialog is waiting for your answer.",
    "feature whenever": "Trang tải lại mỗi khi bạn chọn a hoặc b.",
    "courtesy please": "All merged. Please tell me if anything looks off.",
    "courtesy please share": "All merged. Please share any feedback.",
    "courtesy vi": "Đã merge. Có gì bạn nhắn lại mình nhé.",
    "courtesy vi if": "Đã merge. Nếu còn lỗi, bạn gửi lại log giúp mình nhé.",
    "chore vi": "Việc còn lại: bạn chạy `git push` giúp mình nhé.",
    "sorry": "Cho mình xin lỗi, lượt trước ghi nhầm số.",
    "what I sent": "The hook sends the JSON and gives the pane a badge.",
    "faq": "Notes:\n1. **Why was it slow?** The cache was cold. I suggest no change.\n2. Docs are written.",
    "told problem": "Fixed:\n1. **Slow start?** Gone, the cache is warm now.\n2. **Is it safe?** The hook never fails.",
    "done list": "Done:\n1. **Cache for the parser.** I suggested it last week; it is in.\n2. Docs.",
    "next steps, own pick": "Next steps:\n1. Add the cache (I recommend starting there).\n2. Write the docs.\n3. Run the suite.",
}
NESTED_CHOICE = {
    "vi numbered": "Còn lại:\n\n1. Tài liệu: xong.\n2. Bộ giải mã chưa chạy thật. Bạn chọn một trong ba:\n   (a) chạy trên máy ảo\n"
                   "   (b) chạy trên máy này\n   (c) bỏ, ghi 'chưa kiểm chứng'",
    "en numbered": "Left:\n\n1. Docs: done.\n2. The decoder was not run. You choose one of three:\n   (a) run it in the VM\n"
                   "   (b) run it here\n   (c) skip it",
    "vi bullets in bullets": "- **Bộ giải mã:** bạn chọn một trong hai:\n  - (a) chạy\n  - (b) bỏ",
    "en bullets in bullets": "- **Decoder:** you choose between:\n  - run it in the VM\n  - skip it",
    "en not indented": "- Decoder: you decide:\n- (a) run it\n- (b) skip it",
    "vi wrapped lines": "1. Bộ giải mã chưa chạy thật vì thiếu máy ảo.\n   Giờ bạn chọn một trong hai:\n\n   a) chạy ở đây,\n      mất một giờ\n\n   b) bỏ",
    "en own paragraph": "1. The decoder was not run.\n\n   You choose one of two:\n\n   (a) run it\n   (b) skip it",
    "en imperative": "3. The decoder was not run. Pick one of:\n   1. run it\n   2. skip it",
    "vi imperative": "3. Bộ giải mã: chọn một trong hai:\n   1. chạy\n   2. bỏ",
    "en no colon": "2. The decoder was not run. You pick one of the two.\n   (a) run it\n   (b) skip it",
    "en you can, own pick": "- Decoder not run. You can choose one of two:\n  (a) run it (recommended)\n  (b) skip it",
    "vi you can, own pick": "- Chưa chạy thật. Bạn có thể chọn một trong hai:\n  (a) chạy (mình đề xuất)\n  (b) bỏ",
    "en another item after": "1. Decoder: you choose one of two:\n   (a) run it\n   (b) skip it\n2. Docs: done.",
    "en sub-items": "1. Decoder: you choose one of two:\n   (a) run it\n      - slow\n      - sure\n   (b) skip it",
}
NESTED_REPORT = {
    "status letters": "Status:\n1. Decoder, three parts:\n   (a) reader: done\n   (b) writer: done\n   (c) tests: done",
    "status vi": "Tình trạng:\n1. Bộ giải mã có ba phần:\n   (a) đọc: xong\n   (b) ghi: xong\n   (c) test: đang chạy",
    "chosen": "1. Decoder: you chose one of three yesterday:\n   (a) the VM\n   (b) this machine",
    "chosen vi": "1. Bộ giải mã: bạn đã chọn một trong ba:\n   (a) máy ảo\n   (b) máy này",
    "as chosen vi": "1. Làm theo phương án bạn chọn:\n   (a) xong phần đọc\n   (b) xong phần ghi",
    "feature can": "Done:\n- New picker. You can choose one of:\n  (a) one repo\n  (b) all repos",
    "feature lets": "Done:\n- The picker lets you choose one of:\n  (a) one repo\n  (b) all repos",
    "feature in the dialog": "Done:\n- In the dialog, you pick one of:\n  (a) one repo\n  (b) all repos",
    "feature vi": "Xong:\n- Trong hộp thoại, bạn chọn một trong hai:\n  (a) một repo\n  (b) mọi repo",
    "feature where": "Done:\n- A page where you pick one of:\n  (a) one repo\n  (b) all repos",
    "chores": "Việc còn lại:\n1. Bạn chọn repo rồi chạy:\n   - `git fetch`\n   - `git push`",
    "my next step": "Next steps:\n1. Choose the parser's buffer size:\n   (a) measure 4k\n   (b) measure 64k\n2. Write the docs.",
    "later": "Next:\n1. When the run ends, you choose one of two:\n   (a) keep\n   (b) drop",
    "later vi": "Tiếp:\n1. Khi chạy xong, bạn chọn một trong hai:\n   (a) giữ\n   (b) bỏ",
    "negated": "1. No step where you choose one of them:\n   (a) reader\n   (b) writer",
    "no options": "1. Decoder: you choose one of them.\n2. Docs: done.\n3. Tests: done.",
    "quoted": "1. Added the line \"you choose one of three:\" with its items:\n   (a) one\n   (b) two",
    "which changed": "1. Which parts changed:\n   (a) the reader\n   (b) the writer",
}


# what the round 4 review found: a question answered by what is under it, cues that are only told, questions as content
QUIET_R4 = {
    "question, code": "Why was it slow?\n\n```\n12.3s  json.loads\n```",
    "question, table": "What changed?\n\n| file | lines |\n|---|---|\n| a.py | 12 |",
    "question vi, quote": "Làm sao biết đã xong?\n\n> 12 passed in 3.1s",
    "answers itself": "Is your data safe? Your files were never touched; only the cache was cleared.",
    "answers itself, need": "Do you need to restart anything? The board reloads by itself.",
    "answers itself, next paragraph": "Do you need to restart anything?\n\nThe board reloads by itself.",
    "answers itself vi": "Bạn có cần làm gì không? Mọi thứ tự chạy, kể cả sau khi khởi động lại.",
    "answers itself vi, data": "Dữ liệu của bạn có mất không? Dữ liệu vẫn nguyên, chỉ cache bị xoá.",
    "answered request": "Should I also drop the index? No need: nothing is slow.",
    "states": "The board now shows three states:\n- busy\n- waiting for your answer\n- idle",
    "states vi": "Bảng giờ có ba trạng thái:\n- đang chạy\n- chờ bạn trả lời\n- nghỉ",
    "column": "The new column lists tasks that need your approval.",
    "column vi": "Cột mới liệt kê các việc cần bạn duyệt.",
    "what a message says": "Tests added:\n- the turn ends with a question\n- the message says please confirm",
    "a step for later": "When the installer opens, please confirm the dialog and continue; it is the normal one.",
    "which files": "Which files changed:\n- termhook.py\n- termask.py",
    "decide-once": "Decide-once logic is in place:\n- cache\n- lock",
    "the layout you want": "So the layout you want is in:\n- two columns\n- no header",
    "let me know if": "I restarted the board. Let me know if the badge is still wrong or late.",
    "old rule": "I'll merge once you approve was the old rule; now merges are automatic.",
    "recorded rule": "Rule recorded: you decide about deletes or renames, I decide the rest.",
    "decisions told vi": "Quyết định:\n- dùng SQLite\n- bỏ cache",
    "faq": "FAQ I added to the README:\n- Can I run two boards? Only one per Mac.\n- Can I change the port? In config.json.",
    "faq vi": "FAQ mới:\n- Có chạy được hai bảng không? Chỉ một bảng mỗi máy.\n- Có đổi cổng được không? Đổi trong config.json.",
    "sample prompts": "I added three sample prompts:\n- Do you want to continue?\n- Which file should I open?\n- Merge now?",
    "test names": "The tests now cover:\n- does it block twice?\n- does it ever raise?",
    "only questions under a told line": "The wizard has two pages:\n- Do you want a backup?\n- Should I keep the logs?",
    "single quotes": "The button label is now 'Do you want to restart?' in both languages.",
    "a worker's request told": "The worker asked: do you want the old table dropped? It went on with the default.",
    "a worker's request told vi": "Worker hỏi bạn có muốn xoá bảng cũ không? Nó chạy tiếp với mặc định.",
    "bold faq": "## FAQ added to docs\n\n**Does it work offline?** Yes.\n**Can I roll back?** Each release keeps the last build.\n\n"
                "Written in the docs.",
    "either, settled": "Should it be a lock or a queue? A lock is enough, since only one writer touches the file.",
    "either, settled vi": "Nên dùng khoá hay hàng đợi? Khoá là đủ, vì chỉ một tiến trình ghi.",
    "either, what I did": "Should the index be rebuilt or patched? Patching is faster on small sets, so I went with that.",
    "told whether vi": "Việc tiếp theo mình làm:\n- đo lại thời gian\n- xem cache có đúng không",
}
ASKS_R4 = {
    "question, table": "Which row should I fix first?\n\n| id | bug |\n|---|---|\n| 1 | slow |",
    "question, code blocks": "Which command should I run?\n\n```\nmake a\n```\n\n```\nmake b\n```",
    "then a recommendation": "Merge now? (I recommend yes.)",
    "want me to": "Want me to clean the old branches too? It takes a minute.",
    "ok to": "OK to delete the three stale branches? They are merged.",
    "go ahead": "Ready to merge. Want me to go ahead? I'd say yes.",
    "use, or": "Keep the table or drop it? Both work.",
    "vi nên": "Mình có nên xoá bảng cũ không? Nó chiếm 2 GB.",
    "vi emoji": "Nhánh đã sẵn sàng. Merge luôn nhé? 🙂",
    "en emoji": "The branch is ready. Merge it? 🙂",
    "list, its intro asks": "Hai việc cần hỏi:\n1. **Xoá bảng cũ không?** Bảng này trống.\n2. **Đổi tên repo không?** Tên cũ dễ nhầm.",
    "list, one open item": "About the parser:\n- the cache is in\n- should I drop the old one?",
    "awaiting": "Both drafts are ready. Awaiting your decision.",
    "pending": "The merge is pending your approval.",
    "go-ahead": "I have the plan ready. Give me the go-ahead and I start.",
    "from you": "I need the API host name from you to continue.",
    "from you vi": "Mình cần tên máy từ bạn để chạy tiếp.",
    "without": "I can't continue without your decision on the port.",
    "without vi": "Mình chưa thể chạy tiếp khi chưa có quyết định của bạn.",
    "your pick": "Your pick:\n1. keep the cache\n2. drop it",
    "nested your choice": "1. Docs: done.\n2. Port, your choice:\n   (a) 8765\n   (b) 9000",
    "nested your choice vi": "1. Tài liệu: xong.\n2. Cổng, tuỳ bạn:\n   (a) 8765\n   (b) 9000",
    "the number": "Option 1: keep the cache.\nOption 2: drop it.\n\nTell me the number.",
    "could you": "The host name is missing from your message. Could you send it to me.",
    "vi ý bạn": "Có hai cách:\n- A: nhanh\n- B: sạch\n\nÝ bạn thế nào.",
    "vi ý kiến": "Bạn cho mình ý kiến để làm tiếp:\n- giữ\n- xoá",
    "vi waits": "Hai bản nháp đã xong, đang chờ quyết định của bạn.",
    "if you agree": "If you agree, reply ok and I'll delete the table.",
    "still open, if not": "Trước khi dọn, bảng cũ còn ai dùng không?\n\nNếu không, mình sẽ xoá.",
    "still open, until": "One last thing: are the old logs of any use? I won't touch them until you answer.",
    "still open, not done yet": "File nào là bản đúng? Mình chưa gộp để tránh mất dữ liệu.",
    "a last question vi": "Câu hỏi cuối: bạn có muốn giữ các tệp log cũ không? Chúng chiếm 2 GB.",
    "should, then a remark": "Should empty cells be written as NULL or left blank? Both are valid, but the sheet shows them apart.",
    "a default, unless": "Số lần thử lại có nên cấu hình được không? Mình định để cố định là 3, trừ khi bạn muốn có cờ.",
    "open questions, then a line": "## Open questions\n\n1. Is a cache of 5 minutes enough?\n2. Who reviews it?\n\nThe code is complete.",
    "on your side": "Pending on your side:\n- Confirm the new text\n- Decide on the discount",
    "under a line with a content word": "Before the tests run:\n- the port is free\n- which database do you want?",
    "confirm, and I": "I lean towards the second way. Confirm, and I will write it.",
    "vi gives a number": "Đặc tả không nói bao nhiêu ngày. Bạn cho mình con số, mình sẽ nối vào.",
    "run and paste": "Please run the command below and paste its output:\n\n```\nlsof -i :5432\n```\n\nThe conflict is only on your machine.",
    "a check he reports": "Mình không có quyền ghi. Bạn chạy lệnh dưới rồi báo lại nhé:\n\n```\nmake install\n```",
    "say which": "Say which one and I'll start:\n- parser\n- cache",
}

# round 5: a yes / no question opens item 1 of a next-step list, with a proposal or an invitation to say go behind it
PLAIN_STEPS = "\n2. **Dọn log cũ.** Làm sau khi bản này chạy ổn.\n3. **Viết tài liệu cho cờ mới.** Không gấp."
PLAIN_STEPS_EN = "\n2. **Clean the old logs.** After this one is stable.\n3. **Document the new flag.** Not urgent."
BOLD_ITEM = {
    "proposal and go": "1. **Có thêm bộ nhớ đệm cho trang danh sách không?** Trang này chậm nhất. Tôi đề xuất làm trước vì rẻ. "
                       "Ve nhắn \"làm\" là tôi bắt đầu." + PLAIN_STEPS,
    "go only": "1. **Có thêm bộ nhớ đệm cho trang danh sách không?** Trang này chậm nhất. Ve nhắn “làm” thì tôi bắt đầu."
               + PLAIN_STEPS,
    "proposal only": "1. **Có thêm bộ nhớ đệm cho trang danh sách không?** Tôi đề xuất làm trước vì rẻ." + PLAIN_STEPS,
    "en": "1. **Add a cache for the list page?** It is the slowest. I suggest doing it first. Say \"go\" and I'll start."
          + PLAIN_STEPS_EN,
    "en proposal only": "1. **Add a cache for the list page?** I suggest doing it first." + PLAIN_STEPS_EN,
}
BOLD_ITEM_INTROS = ("", "Việc tiếp theo:\n\n", "## Bước tiếp theo\n\n", "Các bước tiếp theo (đã xếp theo ưu tiên):\n\n",
                    "Next steps, with the tests each one needs:\n\n")
BOLD_ITEM_QUIET = {
    "answered": "1. **Có thêm bộ nhớ đệm không?** Không, trang đã đủ nhanh." + PLAIN_STEPS,
    "explained": "1. **Có thêm bộ nhớ đệm không?** Trang đã đủ nhanh nên bản này để nguyên." + PLAIN_STEPS,
    "faq with advice": "FAQ added:\n1. **Can it run offline?** I suggest the local mode.\n2. **Ports.** See config.json.",
    "faq, questions only": "Câu hỏi đã thêm vào README:\n- Có chạy được hai bảng không? Tôi đề xuất một bảng.\n- Có đổi cổng không? Đổi được.",
    "offer, not a go": "Đã xong phần đo.\n\nMuốn xem log thì nhắn \"log\" là mình gửi.",
    "offer for later": "Đã xong phần đo.\n\nKhi cần chạy lại, nhắn \"chạy\" là mình chạy.",
    "go told": "Đã merge, vì hôm qua bạn đã nhắn \"làm\" là mình làm luôn.",
    "plain steps": "Việc tiếp theo:" + PLAIN_STEPS,
}


# an action held back until Ve agrees (WITHHELD)
WITHOUT_YES = {
    "en report then": "The numbers are in the log.\n\nI won't restart the measurement without a yes.",
    "en will not": "I will not merge it without your go-ahead.",
    "en can't": "I can't delete the branch without your OK.",
    "en cannot": "I cannot push without your approval.",
    "en going to": "I'm not going to restart it without your decision.",
    "en not without": "I can restart it, but not without your go-ahead.",
    "en first": "Without your yes, I won't restart it.",
    "en after and": "The run is stopped, and I won't restart it without your yes.",
    "en after a label": "- Measurement: I won't restart it without a yes.",
    "en more after": "I won't merge without your approval, so tell me.",
    "en restarting": "I will not be restarting anything without your explicit go-ahead.",
    "vi will not": "Mình sẽ không chạy lại phép đo khi chưa có đồng ý của bạn.",
    "vi not yet if": "Mình chưa chạy lại nếu bạn chưa đồng ý.",
    "vi no subject": "Chưa merge nếu bạn chưa duyệt.",
    "vi not been": "Mình không xoá nhánh khi chưa được bạn đồng ý.",
    "vi condition first": "Khi chưa có đồng ý của bạn thì mình sẽ không chạy lại.",
}
WITHOUT_YES_QUIET = {
    "past, a gate": "The script stopped without a yes from the gate.",
    "past, not without": "It was merged, but not without your approval.",
    "past, said": "I said I won't restart it without a yes.",
    "past vi": "Mình đã không chạy lại khi chưa có đồng ý của bạn.",
    "rule never": "The hook never blocks without a reason.",
    "rule list": "Invariants:\n- workers cannot push without Ve's yes\n- plans never touch a checkout",
    "rule, own list": "Rules:\n- I won't push without your approval.",
    "rule named": "The rule: I won't push without your yes.",
    "rule from now": "From now on I won't push without your yes.",
    "rule never mine": "I will never push without your approval.",
    "rule vi": "Mình sẽ không bao giờ push khi chưa có đồng ý của bạn.",
    "rule of the hook vi": "Hook không chặn khi bạn chưa đồng ý.",
    "condition": "If the gate fails, I won't retry without a yes.",
    "another's yes": "I won't merge it without a yes from CI.",
    "a flag": "The script won't run without a yes/no flag.",
    "quoted": 'The note had "I won\'t restart it without a yes." in it.',
    "told": "The message says: I won't restart it without a yes.",
    "yes or no": "I can't say without a yes or no answer from the log.",
    "an OK status": "I can't reproduce it without an OK status.",
    "thanks": "I couldn't have done it without your help, thanks.",
}

# a list of things waiting for Ve: these titles, followed by items
WAIT_ITEMS = "\n1. Gửi thêm câu mẫu.\n2. Tạo remote rồi push."
WAIT_TITLES = (
    "**Việc chờ Ve:**", "## Việc chờ Ve", "**Việc chờ Ve**", "Chờ Ve:", "Cần Ve:", "Ve cần làm:", "### 3. Những việc còn chờ Ve",
    "Còn 2 việc cần Ve quyết định:", "Việc Ve cần làm (không gấp):", "Đã merge xong. Chờ Ve:", "⏳ **Đang chờ Ve duyệt**:",
    "Đến lượt Ve:", "Việc của Ve:", "Waiting for Ve:", "## Waiting for Ve", "**Needs Ve**", "For Ve to do:", "Your turn:",
    "Still waiting on you:", "Things for Ve to decide:", "What I need from you:", "Needs your decision:",
    "Waiting for Ve (not urgent):", "You need to do:", "Việc còn lại cho Ve:", "Awaiting Ve:", "Remaining for Ve:", "To do for Ve:", "Ve needs to:",
    "Việc chờ Ve\n", "## Việc chờ Ve\n\nKhông gấp, làm lúc nào cũng được.\n",
    # everyday variants: a comma / dash qualifier, counts and verbs, next steps / TODO, an emoji pointer
    "Waiting for Ve (nothing urgent):", "Việc chờ Ve, không gấp:", "Two things are waiting for you:", "Next steps for you:",
    "TODO for Ve:", "To-do for Ve:", "Waiting for Ve 👇", "These need Ve:", "Việc chờ Ve (mình không làm được):",
    "Hai việc chờ Ve:", "Waiting for Ve – when you have time:")
WAIT_LISTS = tuple(t + WAIT_ITEMS for t in WAIT_TITLES) + (
    "- Đã xong: bản vá.\n- Chờ Ve:\n  - gửi câu mẫu\n  - push", "**2. Việc chờ Ve**\n- gửi câu mẫu\n- push",
    "Waiting for Ve: (1) send samples, (2) push the branch.", "Waiting for Ve:\n\n| step | why |\n|---|---|\n| push | remote |",
    "Việc chờ Ve:" + WAIT_ITEMS + "\n\nBáo cáo: out/report.md", "Waiting for Ve:\n– push the branch\n– pick the users",
    "Waiting for Ve:\n1\ufe0f\u20e3 push the branch\n2\ufe0f\u20e3 pick the users")
NO_WAIT_LISTS = tuple(t + WAIT_ITEMS for t in (
    "Ve approved this yesterday:", "Ve đã duyệt hôm qua:", "Done while waiting for Ve:", "Nothing is waiting for Ve:",
    "Không có gì chờ Ve:", "Việc không cần Ve:", "Không cần Ve làm gì thêm:", "Waiting for Ve (done):", "Việc chờ Ve (đã xong):",
    "Steps that no longer need you:", "Waiting for the build:", "Chờ máy rảnh:", "What you asked for:", "Việc tiếp theo:",
    "Waiting for Ve — meanwhile I fixed:", "Ve's notes:", "You have two new files:", "Waiting for venv:",
    "Waiting for Ve (resolved):", "Việc chờ Ve (đã giải quyết):", "0 things waiting for Ve:", "Waiting for Ve (none):",
    "Waiting for Ve, now merged:")) + (
    "Waiting for Ve:\n- N/A", "Waiting for Ve:\n- All done.", "Chờ Ve:\n- Xong hết.", "Việc chờ Ve:\n- Không có gì", 
    "Waiting for Ve.\n\nMerged today:\n- the parser", "Chờ Ve:\n- Không có", "## Waiting for Ve\n\nNothing.\n\n- merged the parser",
    "1. Merged\n2. Waiting for Ve\n3. Docs", "The pane was waiting for Ve.", "Waiting for Ve:", "", "```\nWaiting for Ve:\n- push\n```",
    "Merged:\n- the list titled \"Waiting for Ve\"\n- the parser")


class TestPlainQuestion(unittest.TestCase):
    def test_without_yes_flagged(self):
        self.check(WITHOUT_YES, True)

    def test_without_yes_quiet(self):
        self.check(WITHOUT_YES_QUIET, False)

    def test_bold_item_invite_flagged_under_any_intro(self):
        for intro in BOLD_ITEM_INTROS:
            self.check({f"{name} / {intro}": intro + text for name, text in BOLD_ITEM.items()}, True)

    def test_bold_item_invite_quiet_when_not_put_to_him(self):
        self.check(BOLD_ITEM_QUIET, False)

    def test_plain_question_quiet_after_the_review(self):
        self.check(QUIET_R4, False)

    def test_plain_question_flags_after_the_review(self):
        self.check(ASKS_R4, True)

    def test_mutation_gap_only_the_last_two_paragraphs(self):
        self.assertTrue(termhook.plain_question("Do you want the old table dropped?\n\nThe rest is merged."))
        self.assertFalse(termhook.plain_question("Do you want the old table dropped?\n\nThe rest is merged.\n\nAll tests pass."))

    def test_mutation_gap_a_choice_told_is_past(self):
        self.assertTrue(termhook.plain_question("You can pick SQLite or Postgres."))
        for text in ("Hôm qua bạn chọn SQLite hoặc Postgres đều được.", "You can pick SQLite or Postgres, as discussed yesterday."):
            self.assertFalse(termhook.plain_question(text), text)

    def check(self, texts, want):
        for name, text in texts.items():
            for form in (text, "## Kết quả\n\n- xong A\n- xong B\n\n" + text):
                with self.subTest(name):
                    self.assertIs(termhook.plain_question(form), want)

    def test_not_asking_now_negated_or_future(self):
        self.check(NOT_NOW, False)

    def test_not_asking_now_keeps_real_asks(self):
        self.check(STILL_ASKS, True)

    def test_asks_now_missed_shapes(self):
        self.check(ASKS_NOW, True)

    def test_asks_now_ignores_reports(self):
        self.check(REPORTS_NOW, False)

    def test_nested_choice_flagged(self):
        self.check(NESTED_CHOICE, True)

    def test_nested_choice_ignores_reports(self):
        self.check(NESTED_REPORT, False)

    def test_plain_question_flags_questions_and_choices(self):
        for name, text in ASKS.items():
            with self.subTest(name):
                self.assertTrue(termhook.plain_question(text))

    def test_plain_question_ignores_reports(self):
        for name, text in SILENT.items():
            with self.subTest(name):
                self.assertFalse(termhook.plain_question(text))

    def test_plain_question_bounded_time(self):
        for text in ("bạn muốn " * 200000, "- a\n" * 300000, "`" * 500000, '"' * 500000, "(a) " * 200000,
                     "* " * 300000, "chờ bạn x " * 100000, " " * 500000, "*" * 500000 + " x", "khi x sẽ cần bạn chọn " * 50000, "i'll " * 100000 + "once you",
                     "bạn gửi " * 100000, "- send x " * 100000, "then a b c need your " * 50000,
                     "when you choose a, b" + ", b" * 100000, "khi bạn chọn a hay " * 50000,
                     "- you choose one of:\n  - a\n" * 30000, "- " + "you choose " * 50000 + ":\n  - a\n  - b", "? " * 100000,
                     "- a?\n" * 50000, "x:\n" + "- a?\n" * 50000, "'a " * 100000, "nếu bạn đồng ý " * 20000,
                     "i won't " * 50000, "and i won't x without " * 20000,
                     "mình chưa x khi " * 50000,
                     "did " * 100000 + "not without", "a?\n\n" * 50000):
            t = time.process_time()
            termhook.plain_question(text)
            self.assertLess(time.process_time() - t, 3, text[:10])

    def test_plain_question_marks_the_pane_asked(self):
        self.assertTrue(termhook.asked({"last_assistant_message": REPORTED}))
        self.assertFalse(termhook.asked({"last_assistant_message": SILENT["next steps"]}))


class TestStopBlock(TermBase):
    def setUp(self):
        super().setUp()
        self.d = self.tmp / "pane"
        self.d.mkdir()

    def run_hook(self, payload, event="stop"):
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        r = subprocess.run([sys.executable, "-I", HOOK, event, str(self.d)], input=raw, capture_output=True, timeout=20)
        self.assertEqual((r.returncode, r.stderr), (0, b""))
        return r.stdout

    def stop(self, text=REPORTED, **kw):
        return self.run_hook(dict({"hook_event_name": "Stop", "stop_hook_active": False,
                                   "last_assistant_message": text}, **kw))

    def act(self):
        doc = json.loads((self.d / "activity.json").read_text())
        return doc["state"], doc["ask"]

    def transcript(self, *rows):
        p = self.tmp / "t.jsonl"
        p.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return str(p)

    USER = {"type": "user", "message": {"role": "user", "content": "go"}}
    DIALOG = {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "AskUserQuestion", "input": {}}]}}
    ANSWER = {"type": "user", "message": {"content": [{"type": "tool_result", "content": "A"}]}}
    META = {"type": "user", "isMeta": True, "message": {"content": "a skill's text"}}
    SAYS = {"type": "assistant", "message": {"content": [{"type": "text", "text": REPORTED}]}}

    def test_stop_block_decision(self):
        self.run_hook({}, "prompt")
        out = json.loads(self.stop())
        self.assertEqual(set(out), {"decision", "reason"})
        self.assertEqual(out["decision"], "block")
        self.assertIn("AskUserQuestion", out["reason"])
        self.assertNotIn("GhidraMCP", out["reason"])
        self.assertEqual(self.act(), ("busy", None), "the turn goes on: no restart, no badge yet")

    def test_stop_block_never_twice(self):
        self.stop()
        self.assertEqual(self.stop(stop_hook_active=True), b"")
        self.assertEqual(self.act(), ("idle", "asked"))

    RESTATED = "AskUserQuestion is not available here. Option one is the old port, option two the new one; my pick is two."

    def test_after_block_plain_text_again_marks_asked(self):
        self.assertFalse(termhook.plain_question(self.RESTATED))
        self.run_hook({}, "prompt")
        self.assertTrue(self.stop())
        self.assertEqual(self.stop(self.RESTATED, stop_hook_active=True), b"")
        self.assertEqual(self.act(), ("idle", "asked"))
        self.run_hook({}, "idle")
        self.assertEqual(self.act(), ("idle", "asked"))
        self.assertEqual(self.stop(self.RESTATED, stop_hook_active=True), b"")       # another hook kept it going once more
        self.assertEqual(self.act(), ("idle", "asked"))

    def test_after_block_other_events_between(self):
        self.stop()
        for event in ("perm", "wait", "substart", "substop"):
            self.run_hook({"agent_id": "a1"}, event)
        self.run_hook({"source": "compact"}, "start")
        self.stop(self.RESTATED, stop_hook_active=True)
        self.assertEqual(self.act(), ("idle", "asked"))

    def test_after_block_turn_cut_by_an_api_error(self):
        self.stop()
        self.assertEqual(self.stop("API error", hook_event_name="StopFailure"), b"")
        self.assertEqual(self.act(), ("idle", "asked"))

    def test_after_block_ends_with_the_turn_or_a_dialog(self):
        for event in ("prompt", "start", "askq"):
            self.stop()
            self.run_hook({}, event)
            self.stop(self.RESTATED, stop_hook_active=True)
            self.assertEqual(self.act(), ("idle", None), event)
        self.stop()
        self.stop(self.RESTATED)                                  # a new turn without a prompt event
        self.assertEqual(self.act(), ("idle", None))

    def test_after_block_of_another_hook_only_the_text_counts(self):
        self.run_hook({}, "prompt")
        self.assertEqual(self.stop(self.RESTATED, stop_hook_active=True), b"")
        self.assertEqual(self.act(), ("idle", None))
        self.assertEqual(self.stop(stop_hook_active=True), b"")
        self.assertEqual(self.act(), ("idle", "asked"))

    def test_no_question_marker_leaves_no_badge(self):
        self.assertEqual(termhook.NO_QUESTION, "No question for Ve.")
        for text in ("No question for Ve.", " \n\nNo question for Ve. \n", "It was a report.\n\nNo question for Ve."):
            self.run_hook({}, "prompt")
            self.assertTrue(json.loads(self.stop())["reason"].endswith(" No question for Ve."))
            self.assertEqual(self.stop(text, stop_hook_active=True), b"")
            self.assertEqual(self.act(), ("idle", None), text)

    def test_no_question_marker_from_the_transcript(self):
        self.stop()
        said = {"type": "assistant", "message": {"content": [{"type": "text", "text": "No question for Ve."}]}}
        t = self.transcript(self.USER, self.SAYS, said)
        self.run_hook({"hook_event_name": "Stop", "stop_hook_active": True, "transcript_path": t})
        self.assertEqual(self.act(), ("idle", None))

    def test_no_question_marker_anything_else_still_marks(self):
        for text in (self.RESTATED, "No question for Ve. Option one or two.", "No question for Ve.\n\nOne or two.", "no question", ""):
            self.run_hook({}, "prompt")
            self.assertTrue(self.stop())
            self.stop(text, stop_hook_active=True)
            self.assertEqual(self.act(), ("idle", "asked"), text)

    LISTED = ("Bản đo đã xong, 40 test đạt.\n\n**Việc chờ Ve:**\n1. Nhắn mình \"đo lại\" khi máy rảnh để mình đo bản lớn.\n"
              "2. Gửi thêm câu bị gán sai.\n3. Bạn chọn vài người dùng thử giúp mình nhé?\n4. Tạo remote rồi push.\n\n"
              "Báo cáo: out/report.md")
    LISTED_EN = "Measured.\n\n## Waiting for Ve\n- Push the branch.\n- Pick the trial users.\n\nWhich users should I invite?"
    MARKED = "Danh sách đó chỉ để Ve biết.\n\nNo question for Ve."

    def test_wait_list_marker_refused(self):
        for text in (self.LISTED, self.LISTED_EN, unicodedata.normalize("NFD", self.LISTED)):
            self.run_hook({}, "prompt")
            self.assertTrue(self.stop(text))
            self.assertEqual(self.act(), ("busy", None))
            self.run_hook({"agent_id": "a1"}, "substart")                 # events of the steps it now does itself
            self.run_hook({"agent_id": "a1"}, "substop")
            for _ in range(2):                                            # another hook may keep the turn going once more
                self.assertEqual(self.stop(self.MARKED, stop_hook_active=True), b"")
                self.assertEqual(self.act(), ("idle", "asked"), text)
        self.assertNotIn("remote", (self.d / "activity.json").read_text(), "only a boolean is kept")

    def test_wait_list_marker_refused_from_the_transcript(self):
        says = {"type": "assistant", "message": {"content": [{"type": "text", "text": self.LISTED}]}}
        self.assertTrue(self.run_hook({"hook_event_name": "Stop", "transcript_path": self.transcript(self.USER, says)}))
        self.stop(self.MARKED, stop_hook_active=True)
        self.assertEqual(self.act(), ("idle", "asked"))

    def test_wait_list_marker_ends_with_a_dialog_or_the_turn(self):
        for event in ("askq", "prompt", "start"):
            self.assertTrue(self.stop(self.LISTED))
            self.run_hook({}, event)
            self.assertNotIn("wait_list", json.loads((self.d / "activity.json").read_text()), event)
            self.stop(self.MARKED, stop_hook_active=True)
            self.assertEqual(self.act(), ("idle", None), event)

    def test_wait_list_marker_titles(self):
        for text in WAIT_LISTS:
            for form in (text, unicodedata.normalize("NFD", text)):
                with self.subTest(form):
                    self.assertIs(termhook.wait_list(form), True)

    def test_marker_still_ok_without_a_wait_list(self):
        for text in (REPORTED, "Ve approved this yesterday:\n- the port\n\nShould I drop the old table?"):
            self.run_hook({}, "prompt")
            self.assertTrue(self.stop(self.LISTED))                       # an earlier turn's list does not count
            self.run_hook({}, "prompt")
            self.assertTrue(self.stop(text))
            self.stop(self.MARKED, stop_hook_active=True)
            self.assertEqual(self.act(), ("idle", None), text)

    def test_marker_still_ok_titles_that_are_no_wait_list(self):
        for text in NO_WAIT_LISTS:
            with self.subTest(text):
                self.assertIs(termhook.wait_list(text), False)

    def test_marker_still_ok_when_the_list_check_fails(self):
        for broken in (None, mock.Mock(_units=mock.Mock(side_effect=RuntimeError))):
            with mock.patch.object(termhook, "_rules", return_value=broken):
                self.assertIs(termhook.wait_list(self.LISTED), False)
        self.assertIs(termhook.wait_list(None), False)

    def test_wait_list_marker_bounded_time(self):
        for text in ("việc " * 50000, "waiting for ve: 1. " * 9000, "- chờ ve:\n" * 30000, "chờ ve làm " * 20000,
                     "waiting for ve (" * 9000, "the " * 50000 + "\n- a", "*" * 100000, " " * 100000 + "x",
                     "\u2500" * 100000, "\u2500 " * 50000, "1. \u2500" * 25000, ":" * 100000, "\U0001f447" * 50000):
            t0 = time.process_time()
            termhook.wait_list(text)
            self.assertLess(time.process_time() - t0, 2, text[:20])

    def test_wait_list_in_the_marker_message_keeps_the_mark(self):
        for final in ("**Waiting for Ve:**\n1. Push the branch.\n2. Pick the users.\n\n" + termhook.NO_QUESTION,
                      "Đã xong.\n\nViệc chờ Ve:\n- push\n- chọn người dùng\n\nBáo cáo: out/r.md\n\n" + termhook.NO_QUESTION):
            self.run_hook({}, "prompt")
            self.assertTrue(self.stop("The parser is fixed.\n\nShould I drop the old table?"))
            self.stop(final, stop_hook_active=True)
            self.assertEqual(self.act(), ("idle", "asked"), final)

    def test_wait_list_at_the_end_refused(self):
        for title in ("**Việc chờ Ve:**", "Waiting for Ve:", "Needs Ve:", "Your turn:", "## Cần Ve"):
            for tail in ("", "\n\nBáo cáo: out/report.md", "\n\n" + termhook.NO_QUESTION):
                text = f"Measured.\n\n{title}\n1. Send more sentences.\n2. Push the branch.{tail}"
                self.run_hook({}, "prompt")
                self.assertTrue(self.stop(text), text)
                self.assertEqual(self.act(), ("busy", None))
                self.stop(self.MARKED, stop_hook_active=True)
                self.assertEqual(self.act(), ("idle", "asked"), text)
        self.run_hook({}, "prompt")                       # another hook kept the turn going: not refused, marked
        self.assertEqual(self.stop("Waiting for Ve:\n- push\n- pick", stop_hook_active=True), b"")
        self.assertEqual(self.act(), ("idle", "asked"))

    def test_wait_list_at_the_end_not_for_reports(self):
        for text in ("Waiting for Ve (resolved):\n- the port\n- the name", "Waiting for Ve:\n- N/A",
                     "Done:\n- merged the parser\n- the docs", "## Report\n- tests pass\n- docs updated",
                     "Ve approved this yesterday:\n- the port\n- the name", "Done while waiting for Ve:\n- a\n- b",
                     "Waiting for Ve:\n- push\n- pick\n\n" + "Report. " * 60,
                     "Waiting for Ve:\n- push\n\nThe parser:\n- fixed\n\nThe docs are updated.",
                     "Waiting for Ve:\n- push\n\nMerged:\n- the parser\n- the docs"):
            self.run_hook({}, "prompt")
            self.assertEqual(self.stop(text), b"", text)
            self.assertEqual(self.act(), ("idle", None), text)

    def test_wait_list_then_trailers(self):
        for title in ("**Việc của Ve:**", "Việc cho Ve:", "Phần của Ve:", "**For Ve:**", "Waiting for Ve:"):
            for tail in ("\n\nBáo cáo: `out/report.md`\n\n" + termhook.NO_QUESTION, "\n\nReport: out/r.md\n\nThanks!",
                         "\n\nout/r.md\n\nSee the log: `x.log`\n\n" + termhook.NO_QUESTION):
                text = f"Measured.\n\n{title}\n1. Try the demo.\n2. Pick the users.\n3. Push the branch.{tail}"
                self.run_hook({}, "prompt")
                self.assertTrue(self.stop(text), text)            # refused at its first Stop
                self.stop(text, stop_hook_active=True)
                self.assertEqual(self.act(), ("idle", "asked"), text)
        listed = "Waiting for Ve:\n- push\n- pick\n\n"
        for tail in ("Report fixed in the parser\n\nThe docs were updated in the same pass.",
                     "The parser:\n- fixed\n\n" + termhook.NO_QUESTION, "Report: " + "the parser is fixed. " * 20):
            self.assertIs(termhook.wait_list(listed + tail, end=True), False, tail)
        self.assertFalse(termhook.WAIT_HEAD.match("done for ve:"))

    def test_wait_list_above_the_window_still_seen_bounded(self):
        listed = "**Waiting for Ve:**\n1. Push the branch.\n2. Pick the users.\n\n"
        self.assertIs(termhook.wait_list(listed + "The parser is fixed. " * 450), True)       # 9 KB below it
        self.assertIs(termhook.wait_list(listed + "x\n" * (termhook.WAIT_SCAN // 2 + 10)), False)
        self.assertIs(termhook.wait_list(listed + "The parser is fixed. " * 450, end=True), False)

    def test_reason_do_it_yourself(self):
        reason = json.loads(self.stop(self.LISTED))["reason"]
        keys = ("First do yourself every listed step", "runs on this machine, costs nothing and can be undone", "Then ask Ve",
                "AskUserQuestion", "only what only Ve can decide or do", "pushing, money, deleting outside the repo, a choice of goal",
                "asks Ve nothing and lists nothing waiting for Ve", "exactly this last line: No question for Ve.")
        at = [reason.find(k) for k in keys]
        self.assertNotIn(-1, at)
        self.assertEqual(at, sorted(at), "its own steps come before the question, the marker last")

    def test_reason_wait_list_honest(self):
        reason = json.loads(self.stop(self.LISTED))["reason"]
        keys = ("AskUserQuestion", "lists things waiting for Ve stays marked", "the line below does not clear it",
                "shows Ve as waiting until Ve's next prompt", "ask what is left with AskUserQuestion",
                "exactly this last line: No question for Ve.")
        at = [reason.find(k) for k in keys]
        self.assertNotIn(-1, at)
        self.assertEqual(at, sorted(at))
        self.assertNotIn("then end with", reason.lower(), "no promise that the marker clears a wait list")

    def test_never_fails_when_termask_cannot_load(self):
        for broken in (None, "def plain_question(:\n", "raise RuntimeError('x')\n", "import nothing_like_this\n",
                       "def plain_question(text):\n    raise RuntimeError('x')\n", "x = 1\n"):
            home = self.tmp / "copy"
            home.mkdir(exist_ok=True)
            shutil.copy(HOOK, home / "termhook.py")
            (home / "termask.py").unlink(missing_ok=True)
            if broken:
                (home / "termask.py").write_text(broken)
            r = subprocess.run([sys.executable, "-I", "-B", str(home / "termhook.py"), "stop", str(self.d)], capture_output=True,
                               input=json.dumps({"hook_event_name": "Stop", "last_assistant_message": REPORTED}).encode())
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b"", b""), broken)
            self.assertEqual(self.act(), ("idle", None), broken)

    def test_never_fails_load_error_is_no_question(self):
        with mock.patch.dict(termhook._loaded, clear=True), \
                mock.patch.object(termhook.importlib.util, "spec_from_file_location", side_effect=OSError):
            self.assertIs(termhook.plain_question(REPORTED), False)

    def test_never_fails_when_blocks_raises_inside(self):
        with mock.patch.object(termhook, "asked", side_effect=RuntimeError):
            self.assertFalse(termhook.blocks(str(self.d), {"hook_event_name": "Stop"}))

    def test_never_fails_on_a_broken_activity_file_and_repairs_it(self):
        deep = "[" * 200000
        for raw in ('{"agents": 5}', '{"agents": {"a": 1}, "state": [1], "turn": "x", "first": {}, "ask": ["asked"], "dialog": "y"}',
                    "[]", "5", "null", "", "{", deep, '{"agents": ' + deep, '{"blocked": "yes", "ask_at": true}'):
            for event in ("stop", "prompt", "substart", "substop", "askq", "idle", "start"):
                (self.d / "activity.json").write_text(raw)
                self.run_hook({"hook_event_name": "Stop", "last_assistant_message": "Done.", "agent_id": "a1"}, event)
                doc = json.loads((self.d / "activity.json").read_text())
                self.assertIsInstance(doc["agents"], list)
                self.assertIn(doc["state"], ("idle", "busy", "waiting", None))
                for key in ("turn", "first", "ask_at"):
                    self.assertIsInstance(doc[key], (int, float, type(None)))
                self.assertIn(doc["ask"], (None, "question"))
        self.run_hook(deep.encode())                            # the payload too

    def test_stop_block_not_after_a_dialog_beyond_the_tail(self):
        big = {"type": "user", "message": {"content": [{"type": "tool_result", "content": "x" * (termhook.TAIL_MAX + 1000)}]}}
        t = self.transcript(self.USER, self.DIALOG, self.ANSWER, big, self.SAYS)
        for event in ("prompt", "askq", "askdone"):
            self.run_hook({}, event)
        self.assertEqual(self.stop(transcript_path=t), b"")
        self.assertEqual(self.act(), ("idle", "asked"))
        self.assertTrue(self.stop(transcript_path=t), "the dialog was an earlier turn's")
        for event in ("askq", "askdone", "prompt"):
            self.run_hook({}, event)
        self.assertTrue(self.stop(transcript_path=t), "a new prompt: a new turn")

    def test_mutation_gap_dialog_just_inside_the_tail(self):
        big = {"type": "user", "message": {"content": [{"type": "tool_result", "content": "x" * (termhook.TAIL_MAX - 4000)}]}}
        self.assertGreater(termhook.TAIL_MAX, 400 * 1024)
        self.assertEqual(self.stop(transcript_path=self.transcript(self.USER, self.DIALOG, self.ANSWER, big, self.SAYS)), b"")

    def test_mutation_gap_a_sidechain_dialog_is_not_this_turns(self):
        t = self.transcript(self.USER, dict(self.DIALOG, isSidechain=True), self.SAYS)
        self.assertTrue(self.stop(transcript_path=t))
        t = self.transcript(self.USER, self.DIALOG, dict(self.USER, isSidechain=True), self.SAYS)
        self.assertEqual(self.stop(transcript_path=t), b"")

    def test_stop_block_then_dialog(self):
        self.stop()
        self.run_hook({}, "askq")
        self.assertEqual(self.act(), ("waiting", "question"))
        self.run_hook({}, "askdone")
        self.assertEqual(self.stop("Đã xong.", stop_hook_active=True), b"")
        self.assertEqual(self.act(), ("idle", None))

    def test_stop_block_not_for_reports(self):
        for text in (SILENT["report"], SILENT["next steps"], ""):
            self.assertEqual(self.stop(text), b"")
            self.assertEqual(self.act(), ("idle", None))

    def test_stop_block_not_after_a_dialog_in_this_turn(self):
        t = self.transcript(self.USER, self.DIALOG, self.ANSWER, self.META, self.SAYS)
        self.assertEqual(self.stop(transcript_path=t), b"")
        self.assertEqual(self.act(), ("idle", "asked"))
        t = self.transcript(self.USER, self.DIALOG, self.ANSWER, self.USER, self.SAYS)     # an earlier turn's dialog
        self.assertEqual(json.loads(self.stop(transcript_path=t))["decision"], "block")

    def test_stop_block_from_the_transcript_alone(self):
        t = self.transcript(self.USER, self.SAYS)
        out = self.run_hook({"hook_event_name": "Stop", "transcript_path": t})
        self.assertEqual(json.loads(out)["decision"], "block")

    def test_stop_block_not_for_stop_failure_or_other_events(self):
        self.assertEqual(self.stop(hook_event_name="StopFailure"), b"")
        self.assertEqual(self.act(), ("idle", "asked"))
        for event in ("start", "prompt", "idle", "substop", "perm"):
            self.assertEqual(self.run_hook({"hook_event_name": "Stop", "last_assistant_message": REPORTED}, event), b"")

    def test_stop_block_in_the_eureka_pane_has_its_own_reason(self):      # more: test_eureka_asks_orch.py
        (self.d / "role.json").write_text('{"role": "eureka"}')
        self.assertEqual(json.loads(self.stop())["reason"], termhook.EUREKA_REASON)
        self.assertEqual(self.act(), ("busy", None))

    def test_overview_stop_hook_never_blocks(self):
        """The Overview pane (started.json "pane" = its id, written by `termsess.start`) never asks and has no
        AskUserQuestion: a turn listing what waits for Ve is never refused (no REASON, no NO_QUESTION line needed); its
        idle / busy state is still recorded and it is never marked "asked". A repo pane with the same text still blocks."""
        from ccbridge import eureka_ids
        self.assertEqual(eureka_ids.norm(eureka_ids.OVERVIEW), "ov")
        (self.d / "started.json").write_text(json.dumps({"pane": "1", "model": "opus"}))
        self.assertEqual(json.loads(self.stop())["decision"], "block")     # repo pane: today's behaviour
        (self.d / "activity.json").unlink()
        (self.d / "started.json").write_text(json.dumps({"pane": eureka_ids.OVERVIEW, "model": "sonnet"}))
        self.run_hook({}, "prompt")
        self.assertEqual(self.act()[0], "busy")
        for text in (REPORTED, "Ve muốn mình làm gì tiếp?", "Đang chờ Ve:\n- duyệt merge của ccbridge P64"):
            self.assertEqual(self.stop(text), b"", text)
            self.assertEqual(self.act(), ("idle", None), text)    # a wait for Ve is a fact: no "asked" badge
        self.assertEqual(self.stop(transcript_path=self.transcript(self.USER, self.SAYS)), b"")
        self.assertEqual(self.act(), ("idle", None))

    def test_stop_block_survives_bad_input(self):
        for raw in (b"", b"not json", b"[1]", b"\xff\xfe", b'{"hook_event_name": "Stop", "last_assistant_message": 5}',
                    b'{"hook_event_name": "Stop", "transcript_path": "/nonexistent"}',
                    b'{"hook_event_name": "Stop", "last_assistant_message": "\\ud800?", "transcript_path": 3}'):
            out = self.run_hook(raw)
            self.assertTrue(out == b"" or json.loads(out)["decision"] == "block")
        bad = self.transcript([1], {"type": "assistant", "message": 3}, {"type": "assistant", "message": {"content": [3]}})
        self.assertEqual(json.loads(self.stop(transcript_path=bad))["decision"], "block")

    def test_stop_block_closed_stdout(self):
        r, w = os.pipe()
        os.close(r)
        try:
            p = subprocess.run([sys.executable, "-I", HOOK, "stop", str(self.d)], stdout=w, stderr=subprocess.PIPE,
                               input=json.dumps({"hook_event_name": "Stop", "last_assistant_message": REPORTED}).encode())
        finally:
            os.close(w)
        self.assertEqual((p.returncode, p.stderr), (0, b""))


if __name__ == "__main__":
    unittest.main()
