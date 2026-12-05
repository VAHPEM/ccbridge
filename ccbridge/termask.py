# -*- coding: utf-8 -*-
"""Does a turn's last message ask Ve something in plain text? `plain_question(text)`, for the Stop hook (`termhook`).

Regex rules, Vietnamese and English, precision first: a wrong "yes" costs an extra turn. Looked at: the last two prose
paragraphs and the lists around them, without code, quotes, tables and URLs (`_units`). Yes: a closing "?"; a "?" with
something after it when it requests (REQUEST) or Claude's own proposal follows (PROPOSAL), not when Claude answers it
(`_question`; in a list, its intro counts: an FAQ asks nothing); a cue that asks by itself (STRONG, WHETHER) or next to
options (WEAK); an action held back until his yes (WITHHELD); work that runs when he chooses (ON_CHOICE); a polite
request for something he has (SUPPLY); a list item that ends with a choice put to Ve, options nested below (NESTED). No:
a need that is negated, conditional, past, comes only later or is only described (`_cue`). Run by path from an isolated
script: it imports nothing of ccbridge. Standard library only."""
import re
import unicodedata

CLOSING = re.compile(r"[?？][^\w?？§]*$")   # a question's mark, then only markdown, brackets, an emoji
SCAN_MAX = 8000                       # characters of the message's end looked at, code blocks and quotes already out
FENCE = re.compile(r"\s{0,3}(?:[-*+] +|\d+[.)] +)?(`{3,}|~{3,})")
DROP = re.compile(r"`[^`\n]*`|https?://\S+|\"[^\"\n]{0,300}\"|“[^”\n]{0,300}”|«[^»\n]{0,300}»"
                  r"|(?<!\w)'[^'\n]{1,200}'(?!\w)|‘[^’\n]{1,200}’(?!\w)")
ITEM = re.compile(r"\s*(?:[-*+•–] +|\d\ufe0f?\u20e3 *|[*_]*\(?(?:\d{1,2}|[a-h])[.)][*_]* +)")
SENTENCE = re.compile(r"(?<=[.!?？…])[*_)\"']*\s+")
YOU = r"(?:bạn|anh|chị|ve|you)"
DECIDE = r"(?:chọn|quyết(?: định)?|duyệt|xác nhận|trả lời|cho biết|cho ý kiến|đồng ý|cho phép|chốt)"
TO_DECIDE = r"(?:choose|pick|decide|approve|confirm|answer|reply|select)"
THE_CHOICE = r"(?:choice|decision|answer|approval|confirmation|go-ahead|call|pick|reply|input|ok)"
THE_CHOICE_VI = r"(?:quyết định|ý kiến|xác nhận|phê duyệt|câu trả lời|lựa chọn)"
# asks by itself
STRONG = re.compile("|".join((
    rf"\b(?:chờ|đợi|cần|nhờ|mời|xin) {YOU}:? (?:\w+ ){{0,2}}?{DECIDE}\b",
    rf"\b{YOU} (?:hãy )?{DECIDE} (?:giúp|nhé|đi)\b", r"\b(?:chọn|quyết|chốt) giúp\b",
    rf"\bcho (?:mình|tôi|em) biết (?:{YOU}|là|nên|có|chọn|cách|phương án)\b",
    rf"\b{YOU} (?:muốn )?(?:chọn|muốn|thích|theo) (?:phương án|cách|hướng|cái|bên|bản) nào\b",
    rf"\b{YOU} (?:ok|đồng ý|duyệt|gật|xác nhận|chốt|trả lời) (?:thì|là|rồi) (?:mình|tôi|em)\b",
    r"^trả lời (?:[a-d1-4]|§|có|ok)\b",
    rf"\btùy {YOU}(?: (?:chọn|quyết)\b|\W*$)",
    rf"\b{YOU} (?:hãy )?cho (?:mình|tôi|em) (?:xin )?(?:một )?(?:ý kiến|quyết định|lựa chọn|câu trả lời)\b",
    rf"\bý (?:kiến )?(?:của )?{YOU} (?:thế nào|ra sao|sao|là gì)\W*$", rf"^{YOU} (?:thấy|nghĩ) (?:thế nào|sao)\W*$",
    rf"\b(?:chờ|đợi|cần|xin) (?:\w+ )?{THE_CHOICE_VI} (?:của|từ) {YOU}\b",
    rf"\b(?:mình|tôi|em) cần [^.,;:]{{1,60}} từ {YOU}\b",
    rf"\b(?:mình|tôi|em) (?:không|chưa) thể (?:làm|chạy|đi|tiếp)\b[^.,;:]{{0,40}} (?:nếu|khi) (?:không|chưa) có "
    rf"{THE_CHOICE_VI} (?:của|từ) {YOU}\b",
    rf"^nếu {YOU} (?:đồng ý|ok|duyệt)(?: thì|,)? (?:hãy )?(?:trả lời|nhắn|nói|gõ)\b",
    rf"\b{YOU} [^.;:]{{0,60}}\b(?:rồi|và|xong) (?:báo|nhắn|gửi|dán)\b[^.;:]{{0,20}}(?: mình\b| tôi\b| em\b| nhé\b"
    rf"| giúp\b)",
    rf"\b{YOU} (?:hãy )?{DECIDE}\b[^.;:]{{0,60}} giúp (?:mình|tôi|em)\b", rf"^{YOU} cho (?:mình|tôi|em) biết\b",
    rf"\b{YOU} (?:trả lời|xác nhận|cho biết|cho ý kiến|chốt|duyệt)\b[^.;:]{{0,60}} nhé\W*$",
    r"^cho (?:mình|tôi|em) biết (?!nếu\b)",
    rf"\b{YOU} [^.;:]{{1,60}} (?:và|rồi) cho (?:mình |tôi |em )?biết\b",
    rf"\b{YOU} cho (?:mình|tôi|em) (?!biết\b|phép\b)[^.;:]{{2,60}}(?:,| và| rồi| để| là| thì) (?:mình|tôi|em)\b",
    r"^(?:confirm|approve),? and (?:i|we)\b",
    r"^(?:please|pls) (?:run|open|check|try|test)\b[^.;:]{0,80} and (?:paste|send|share|tell|report|confirm|reply"
    r"|let me know)\b",
    r"^(?:run|open|check|try|test|read|review|look at)\b[^.;:]{0,80} and (?:paste|send me|tell me|let me know"
    r"|say whether)\b", r"^reply with (?:the|what|your|an?)\b",
    rf"\b(?:awaiting|pending) your (?:\w+ )?{THE_CHOICE}\b",
    rf"\bgive me (?:the|a|your) (?:green light|{THE_CHOICE})\b",
    r"\bi (?:still |only |just )?need (?!nothing|no\b|anything)[^.,;:]{1,60} from you\b",
    r"\b(?:i|we) (?:can't|cannot|can not) (?:continue|proceed|go (?:on|ahead|further)|move on|start|finish|merge)\b"
    rf"[^.,;:]{{0,40}} without your (?:\w+ )?{THE_CHOICE}\b",
    r"^if (?:you (?:agree|approve)|you(?:'re| are) (?:ok|okay|fine)|that(?:'s| is) (?:ok|okay|fine))\b[^.;:]{0,30}?,? "
    r"(?:please |just )?(?:reply|say|answer)\b",
    r"^(?:just |please )?(?:say|tell me) which\b", r"^(?:just |please )?(?:tell|send|give) me (?:the|a|your) "
    r"(?:number|letter|option|choice|pick)\b(?! of\b)", r"^(?:nhắn|gõ|nói|cho) (?:cho )?mình (?:số|chữ|phương án)\b",
    rf"\bwait(?:ing|s)? (?:for|on) (?:you to {TO_DECIDE}|your (?:\w+ )?{THE_CHOICE})\b",
    rf"\bneeds? (?:you to {TO_DECIDE}|your (?:\w+ )?{THE_CHOICE})\b", r"\bdecision needed\b",
    rf"\b{THE_CHOICE} from you\b", r"^(?:reply|answer|respond|say) (?:with )?(?:[a-d1-4]\b|yes\b|ok\b|§)",
    r"(?:^|\b(?:it's|it is|that's|is) )your call\b", r"(?:^|\b(?:it's|it is|that's) )up to you\W*$",
    r"\b(?:let me know|tell me) (?:which|whether|what you(?:'d| would)? (?:want|prefer|like|think)"
    r"|how you(?:'d| want))\b",
    rf"(?:^|\W)(?:please|pls) {TO_DECIDE}\b",
    r"^(?:(?:how |what |which \w+ )?(?:do you want|would you (?:like|prefer))|(?:shall|should) (?:i|we)|which one)\b")))
# "I won't restart it without a yes": waits for his yes. First person; its "not" skips _cue (STANDING: quiet)
NO_I = r"(?:i|we)(?: won't| will not| can't| cannot| can not|(?: am|'m| are|'re) not going to)"
A_YES = (r"(?:(?:a|an) (?:(?:explicit|clear) )?(?:yes|go-ahead|ok|okay)|your (?:\w+ )?(?:yes|go-ahead|go ahead|ok|okay"
         r"|approval|decision))\b(?=\W*$| ?[.,;:!?)—]| (?:from (?:you|ve)|first|on|for|to|so|and|but)\b)")
OK_VI = r"(?:đồng ý|ok|duyệt|cho phép|gật|xác nhận|quyết định|chốt)"   # his yes, and below: it is not there yet
NO_OK = (rf"(?:(?:chưa|không) (?:có|được) (?:sự |lời )?(?:{OK_VI} (?:của|từ) {YOU}|{YOU} {OK_VI})"
         rf"|{YOU} (?:chưa|không) {OK_VI})\b")
WITHHELD = re.compile("|".join((
    rf"(?:^|[,;:—] |\b(?:and|so|but|then|now) ){NO_I}\b[^.,;:]{{0,80}}?\bwithout {A_YES}",
    rf"(?:^|[,;—] )(?:but |and )?not without {A_YES}", rf"^without {A_YES},? {NO_I}\b",
    rf"(?:^|[,;:—] |\b(?:nên|còn|và|nhưng) )(?:(?:mình|tôi|em) (?:sẽ )?(?:không|chưa)|(?:sẽ )?chưa)\b[^.,;:]{{0,80}}?"
    rf"\b(?:khi|nếu|mà) {NO_OK}",
    rf"^(?:khi|nếu) {NO_OK}(?: thì|,) (?:mình|tôi|em) (?:sẽ )?(?:không|chưa)\b")))
STANDING = re.compile(r"\b(?:never|always|from now on|going forward|in (?:the )?future|by default|từ (?:giờ|nay)"
                      r"|bao giờ|mặc định)\b|^(?:if|when|nếu|khi|sau khi) (?!you\b|bạn\b|chưa\b|không có\b)"
                      r"|\b(?:was|were|did|had)\b[^.;:]{0,100}\bnot without\b|\b(?:rule|policy|quy tắc|nguyên tắc):")
# asks only together with options: a list next to it, or alternatives in the same sentence
WEAK = re.compile("|".join((
    rf"\b{YOU} (?:(?:có thể|muốn|nên|cần|hãy|thích) )*(?:chọn|muốn|quyết định|duyệt|thích)\b",
    r"^(?:hãy )?chọn\b", r"^hãy quyết định\b", r"\b(?:phương án|cách|hướng|cái) nào\b",
    rf"^(?:so )?your (?:choice|pick|call)\W*$", rf"^(?:lựa chọn|quyết định) của {YOU}\W*$",
    rf"\byou (?:(?:can|could|may|need to|want to|have to|should) )*(?:want|prefer|{TO_DECIDE})\b",
    r"^(?:choose|pick|decide|select|approve)\b(?!-)", r"^which (?:one|way|option)\W*$",
    r"^let me know\b(?! (?:if|how|when|once)\b(?! (?:i|we) should\b))",
    r"^which\b.* (?:you(?:'d| would)? (?:want|prefer|like)|(?:should|shall) (?:i|we))\b")))
# a yes / no question without its mark, not one told: "Đã thử xem chạy trên 3.9 có được không"
WHETHER = re.compile(rf"\b(?:đồng ý|được|ok|okay|đúng|phải) (?:không|chứ)\W*$"
                     rf"|\b{YOU} (?:có )?(?:muốn|đồng ý)\b.* (?:không|nào|gì)\W*$")
INDIRECT = re.compile(r"(?<!bạn )\b(?:xem|kiểm tra|thử|liệu|hỏi)\b")
# "the column lists tasks that need your approval", "the message says please confirm": the words are told, not said to him
DESCRIBES = re.compile(
    r"\b(?:lists|shows|counts|marks|tracks|displays|groups|highlights|filters|collects|says|reads|contains|prints"
    r"|liệt kê|hiển thị|hiện|đếm|đánh dấu|lọc|gom|thống kê)\b"
    r"|\b(?:column|badge|label|button|tab|filter|state|marker|cột|nhãn|nút|trạng thái|bộ lọc)\b.*"
    r" (?:that|which|for|các|những|việc|mục)\b")
# "the layout you want is in", "việc bạn muốn": which thing, not a wish asked for (WEAK only)
RELATIVE = re.compile(r"(?<!which of )\b(?:the|a|an|this|that|your) (?:\w+ ){1,2}$"
                      r"|\b(?:việc|điều|thứ|bản|màu|tên|kiểu|(?:các|những) \w+) $")
# a rule told: "you decide about deletes, I decide the rest", "... was the old rule"
RULE = re.compile(r"\b(?:was|is) (?:the|an?) (?:\w+ )?(?:rule|policy|behaviou?r|default|wording)\b"
                  r"|\b(?:rule|policy|quy tắc|nguyên tắc)(?: \w+){0,3}:"
                  r"|\b(?:i|mình|tôi) (?:tự )?(?:decide|quyết)\b")
FOR_LATER = re.compile(rf"^(?:when|once|after|khi|sau khi) (?!{YOU}\b)[^,]*, (?:please|pls)\b")     # a step for later
# before a cue, in its clause: negated, conditional, past, or what a feature lets him do
NOT_NOW = re.compile(r"\b(?:không|chẳng|đừng|khỏi|hết|nếu|khi|như|theo|đã|chưa|not|never|no|nothing|without|if|when"
                     r"|while|once|as"
                     r"|unless|already)\b|n't\b|\b(?:cho phép|để|giúp|lets?|allows?|dạng|kiểu|cụm từ|phrase|like) $")
# where a new clause begins: a "not" before it says nothing about the cue ("not merged because it needs your approval")
CLAUSE = re.compile(r"[,;:()—]|(?<!phải )\b(?:vì|nhưng|ngoài|trừ)\b|(?<!not )\b(?:because|but|except)\b")
NOTHING = re.compile(r"\b(?:nothing|none|neither|no one|(?:không|chưa|chẳng) (?:có|còn) (?:gì|việc|mục|câu|điều|ai))\b")
NONE_AFTER = re.compile(r"(?: gì| now| today)?\s*(?::|—|-|\bthì\b|\bis\b|\bare\b)\s*"
                        r"(?:nothing|none|(?:hiện )?(?:không|chưa) (?:có|còn)\b|không\W*$)")
NONE_ITEM = re.compile(r"\W*(?:nothing|none|không|chưa|(?:không|chưa) có)(?: gì| việc nào| mục nào)?"
                       r"(?: now| yet| cả| hết)?\W*$")
# Claude waits for / needs Ve, but only later: "rồi xin bạn chọn", "when it ends I'll need your decision"
WAITS = re.compile(rf"\W*(?:chờ|đợi|cần|nhờ|mời|xin|wait|need|is|it's|it is|that's|{THE_CHOICE})")
WAITS_BEFORE = re.compile(r"\b(?:chờ|đợi|cần|nhờ|mời|xin|hỏi|ask|need) $")
THEN = re.compile(r"(?<!since )\bthen (?:\w+ ){0,4}$|(?:\bi'll then|\blater) (?:\w+ ){0,4}$"
                  r"|(?:(?<!xong )\brồi|\bsau đó|\blúc đó|\bkhi đó) (?:(?:mình|tôi|em|sẽ|mới|lại) )*$")
LATER = re.compile(rf"\b(?:khi|lúc|when|after) (?!{YOU}\b).*\b(?:will|sẽ|mới|then|rồi)\b"
                   rf"|\b(?:khi|when|after) (?!{YOU}\b).*'ll\b"
                   rf"|\b(?:once|as soon as) (?!{YOU}\b)|\b(?:đợi|chờ) (?!{YOU}\b).*\bxong\b")
WILL = re.compile(r"(?:\bwill|'ll|\bsẽ|\bmới) (?:\w+ ){0,3}$")
LATER_AFTER = re.compile(rf" (?:later|sau này|lúc đó|khi đó|at that point)\b"
                         rf"|[^.,;]{{0,80}}(?<!trước )\b(?:khi|when|once|after) (?!{YOU}\b)")
# work that runs "as soon as you choose a, b or c": waits for Ve now
WHEN_YOU = rf"(?:(?<!mỗi )\bkhi|\bas soon as|\bonce|\bwhen|\bafter|\buntil) {YOU} (?:have )?"
LABELS = r"\(?[a-h1-9]\)?(?:(?:, ?| ?/ ?|,? (?:or|and|hay|hoặc|và) )\(?[a-h1-9]\)?)+(?!\w)"
APPROVE = r"(?:approve|confirm|decide|say (?:go|so|yes|ok|the word)|duyệt|chốt|quyết|đồng ý|xác nhận|gật)"
ON_CHOICE = re.compile("|".join((
    rf"{WHEN_YOU}(?:chọn|chốt|choose|chose|pick|select|decide on) (?:(?:options?|between|giữa|phương án|cách) )?"
    rf"(?:{LABELS}|(?:one of|một trong) (?:\w+ ){{0,3}}(?:options|choices|phương án|cách|lựa chọn)\b)",
    rf"(?:\bi'll|\b(?:i|we) (?:will|can)|\b(?:mình|tôi|em) (?:sẽ|có thể|chạy|làm|bắt đầu|tiếp tục|merge))"
    rf" (?:(?!để )\w+ ){{0,5}}?{WHEN_YOU}(?:{APPROVE}\b|(?:chọn|choose|pick)(?: xong)?\W*$)",
    rf"^{WHEN_YOU}{APPROVE}\b[^.;:]*, (?:i'll|i will|i can|mình|tôi|em)\b",
    rf"\b(?:blocked|paused|on hold|waits?|waiting|chờ|đợi|dừng)(?: lại)? (?:\w+ ){{0,2}}?"
    rf"{WHEN_YOU}(?:{APPROVE}|chọn|choose|pick)\b")))
# a polite request for something only Ve has ("please send the rest of your message"); not "... if you see a bug"
GIVE = r"(?:(?:re-?)?send|share|paste|provide|give|attach|upload|specify|clarify|describe|tell me)"
SUPPLY = re.compile("|".join((
    rf"(?:^|[,;] |\b(?:so|and|could you|can you) )(?:please|pls) {GIVE}\b", rf"^{GIVE}\b.*\bplease\W*$",
    rf"^(?:could|can|would) you (?:please )?{GIVE}\b",
    rf"^{GIVE}\b.* (?:and i(?:'ll| will| can)|so (?:that )?i can)\b", rf"\bneed you to {GIVE}\b",
    rf"(?:\b{YOU}|\b(?:vui lòng|làm ơn|phiền {YOU})) (?:(?:vui lòng|hãy|có thể) )*(?:gửi|dán|đưa|cung cấp|bổ sung"
    r"|mô tả|làm rõ|(?:nói|gõ|nhắn) (?:rõ|thêm|lại|nốt|tiếp))\b(?!.* cho (?!mình|tôi|em|biết)).*\b(?:giúp|nhé|nha"
    r"|với|hộ|đi)\b",
    r"^(?:vui lòng|làm ơn) (?:gửi|dán|cung cấp|bổ sung|mô tả)\b", r"\bcho (?:mình|tôi|em) xin (?!lỗi)")))
COURTESY = re.compile(rf"\b(?:nếu|có gì|cần gì|thấy gì|gì thêm|khi nào|anything|whenever|any (?:\w+ )?(?:issue"
                      rf"|problem|question"
                      rf"|feedback|bug|error|comment|thought)s?|^if|if {YOU} (?:want|need|see|notice|hit|find"
                      rf"|run into|like))\b")
GO = re.compile(r"(?:^|[;,:—] ?)(?:just )?say (?:go|yes|ok|the word|§),? and (?:i|we|it)\b"
                r"|\b(?:nói|bảo|gật|nhắn) (?:ok|có|làm|đi|một tiếng|§) (?:là|thì) (?:mình|tôi|em)\b")
# an offer for some other time, not a "go" waited for: "Muốn xem log thì nhắn §", "Khi cần, nhắn §"
OFFER = re.compile(rf"^(?:khi|lúc|mỗi|muốn|cần|sau này|later|when) (?!{YOU}\b)|\blúc nào\b|\bsau này\b")
# "1. Add a cache for X? I suggest doing it first.": a step put to Ve, not a FAQ line or a told problem
ASKING_WORD = re.compile(r"(?:why|how|what|who|where|when|is|are|was|were|do|does|did|has|have|vì sao|tại sao|sao"
                         r"|làm sao|là gì)\b")
SETTLED = re.compile(r"\W*(?:yes|no|nope|yep|done|có|không|rồi|xong)\b")
PROPOSAL = re.compile(r"\b(?:i(?:'d| would)? (?:suggest|recommend|propose)|my (?:pick|suggestion|recommendation|vote)"
                      r"|(?:mình|tôi|em) (?:đề xuất|đề nghị|khuyên|nghiêng))\b")
PAST = re.compile(r"\b(?:đã|rồi|xong|hôm qua|you (?:chose|picked|decided|approved|asked)|yesterday|already)\b")
ALTERNATIVES = re.compile(r"\b(?:hay|hoặc|or)\b|(?:^|\W)\(?[a1][).] .*\W\(?[b2][).] ")
# "2 things need you:" asks when an item of its list is a decision
NEEDS_YOU = re.compile(rf"\b(?:chờ|đợi|cần) (?:phía |bên )?{YOU}:$|\b(?:pending|open|waiting|left) on your (?:side"
                       rf"|end):$|\b(?:needs? you|waiting (?:for|on) you|need from you):$")
DECISION = re.compile(rf"^\W*(?:(?:\d{{1,2}}|[a-h])[.)] +)?(?:{DECIDE}|{TO_DECIDE})\b")
# a list item that ends "you choose one of three:", its options nested below: a clause of its own, put to Ve
ONE_OF = r"(?:(?:một|1) trong|one of|between|giữa|(?:một|one)\W*$)"
CHOOSE = r"(?:chọn|quyết định|quyết|chốt|choose|pick|decide|select)"
NESTED = re.compile(rf"(?:^|[,;:—-] )(?:(?:so|now|here|nên|vậy|giờ|bây giờ|ở đây|việc này|phần này"
                    rf"|cái này)(?: thì)?,? )?(?:"
                    rf"{YOU} (?:(?P<can>có thể|can|could|may) |(?:muốn|cần|hãy|phải|need to|have to|should"
                    rf"|must) )*{CHOOSE}"
                    rf"(?:\W*$| (?:{ONE_OF}|(?:which|how|whether|cách|phương án|hướng)\b))|(?:hãy )?{CHOOSE} {ONE_OF}"
                    rf"|your (?:choice|pick|call)\W*$|(?:{THE_CHOICE_VI} của|tùy) {YOU}\W*$)")
NOT_NESTED = re.compile(r"\b(?:if|when|once|after|until|nếu|khi|sau|đợi|(?:in|on|from) (?:the|a|an|each)"
                        r"|(?:trong|ở|trên) (?:hộp|trang|menu|cửa sổ|bảng|tab))\b")
MY_PICK = re.compile(r"\brecommended\b|\bđề xuất\b|\bnên chọn\b")
LABEL = re.compile(r"\W*([a-h]|\d{1,2})[.)]")
# a question with something after it asks only as a request; "Do you need to restart? It reloads by itself." does not
ACT = (r"(?:xoá|xóa|merge|giữ|đổi|chạy|làm|tắt|bật|bỏ|push|commit|gộp|tách|sửa|dùng|để|triển khai|khởi động lại"
       r"|tiếp tục|thêm|chọn)")
WANT = r"(?:want|prefer|like|agree|approve|think|mean|confirm|care|mind|still (?:need|use))"
REQUEST = re.compile("|".join((
    rf"\b(?:do|did) you (?:(?:also|really|even|actually) )?{WANT}\b", r"\bwould you (?:like|prefer|mind|rather)\b",
    r"\bwant me to\b", r"^(?!why\b|how should (?!i\b|we\b)).*\b(?:shall|should)\b(?!.* have\b)",
    r"^(?!(?:why|was|were|did|does|had|vì sao|tại sao)\b).*(?:, (?:or|hay)\b|: .*\b(?:or|hay)\b)",
    r"^(?:could|would|will) you\b",
    r"\bacceptable\b|\bchấp nhận được\b", r"^(?:ai|có|khi nào|bao giờ|\w+ nào)\b.*\bnên\b",
    rf"\bgiúp (?:mình|tôi|em)\b|\b{YOU} \w+ giúp\b",
    r"^(?:như )?(?:vậy|thế)(?: này)? (?:có )?(?:ổn|được|ok|đúng)\b",
    r"^(?!vì sao|tại sao).*\b(?:mình|tôi|em)\b.*\b(?:hay\b|chứ\W*$)", rf"\b{YOU} cho (?:mình|tôi|em)\b",
    r"^(?:so |then |and )?(?:can|may|could) i\b", r"^can you (?:please )?(?:confirm|check|send|share|paste|tell"
    r"|give|approve|review|restart|choose|pick|look|try|say|open)\b",
    r"^(?:is it |is that |is this )?(?:ok|okay|fine|good|alright|all right) (?:to|if|with|for)\b",
    r"^ready (?:to|for me)\b",
    r"^(?:is|are) (?:that|this|it|these|those|you) (?:ok|okay|fine|acceptable|happy|alright)\b(?=\W*$| (?:with|for"
    r"|if)\b)",
    r"\bdo you (?:still |already )?have (?!to\b)", rf"\b{YOU} (?:còn|vẫn) cần\b", rf"\b{YOU}\b.* chưa\W*$",
    r"\bnên\b.* hay\b",
    r"^(?:go ahead|proceed)\b", r"\b(?:any (?:preference|objection)s?|sounds? good|your (?:choice|pick|call))\b",
    r"^(?:merge|push|ship|delete|drop|remove|restart|commit|start|deploy)\b.* (?:now|anyway|too|as is)\W*$",
    r"^(?:keep|use|merge|delete|drop|start)\b.* or\b",
    r"^(?:what|which|where)(?:'s| is| are) your\b", r"\byou (?:want|prefer|have in mind)\W*$",
    rf"\b{YOU} (?:(?:có|còn|vẫn|cũng|thực sự|định) )*(?:muốn|đồng ý|thích|chọn|chốt|duyệt|cho phép|ưng|quyết"
    rf"|xác nhận|cần giữ"
    r"|(?:thấy|nghĩ) (?:sao|thế nào|được|ổn)|gửi|giúp)\b", rf"\bcủa {YOU} là (?:gì|bao nhiêu|nào)\b", rf"\bý {YOU}\b",
    rf"\b{YOU} có thể (?:gửi|dán|cho|xác nhận|kiểm tra|xem|giúp)\b",
    r"\b(?:nhé|nha|đồng ý không|(?:được|ok|ổn) chứ)\W*$",
    r"\b(?:mình|tôi|em) (?:có )?(?:nên|cần)\b", r"\b(?:mình|tôi|em)\b.* được (?:không|chưa)\W*$",
    rf"^(?:vậy |giờ |có nên |nên )?(?:(?:mình|tôi|em) )?{ACT}\b(?!.*\bđược không).* (?:không|luôn)\W*$",
    rf"^(?:vậy |giờ |nên )?(?:(?:mình|tôi|em) )?{ACT}\b.* hay\b", rf"\b{ACT}\b(?: \w+){{0,3}} nào\W*$")))
# asks when a list, its options, follows
OPTIONS_Q = re.compile(r"\b(?:phương án|cách|hướng|cái|bên|bản) nào\b|^which (?:one|way|option)\b|\bhay\b")
# a question told, not asked
REPORTED = re.compile(r"(?<!mình )(?<!xin )(?<!muốn )(?<!cần )(?<!câu )\bhỏi\b|\basked\b|\byour question\b")
ANSWERED = re.compile(r"\W*(?:(?:yes|no|yep|nope|done|có|không|được|đúng|rồi|chưa)\W*(?:[,.:;!—-]|$)"
                      r"|no need|not (?:yet|needed|necessary|really)|already|không cần|chưa cần|because)")
# after a question of two alternatives, or of what should be: Claude tells what it settled on
EITHER = re.compile(r"\b(?:or|hay|should|nên)\b")
CHOSEN = re.compile(r"^(?:(?:a|an|the) )?(?:\w+ ){1,3}(?:is|are|was|là) (?:enough|sufficient|fine|đủ|đúng)\b"
                    r"|\b(?:so )?i (?:went with|chose|picked|settled on)\b|\b(?:nên )?(?:mình|tôi|em) đã (?:chọn"
                    r"|dùng|theo)\b")
# after a question: it is still open ("If not, I'll delete it.", "I won't touch them until you answer.")
OPEN = re.compile("|".join((
    r"^(?:without (?:that|this|it|an answer)|if (?:so|not|yes|no)|until then|let me know (?!if\b))\b",
    r"^if [^.;:]{2,40}?,? (?:i|we)(?:'d|'ll| will| would| can)\b", r"^(?:cho )?(?:tới|đến) lúc đó\b",
    r"^(?:còn )?nếu (?:(?:\w+ ?){1,2},|[^.;:]{1,40} (?:mình|tôi|em)\b)",
    r"^i (?:haven't|have not|didn't|did not|won't|will not) (?:merge|delete|touch|change|remove|push|start|drop)",
    r"^(?:mình|tôi|em) (?:chưa|không) (?:gộp|xoá|xóa|đụng|sửa|đổi|merge|push|làm|chạy|động|cài|quyết)\b",
    r"^(?:either|both|fine either way|cả hai|cái nào)\b.* (?:works?|fine|ok|valid|được)\b",
    r"\b(?:i am|i'm) (?:pausing|stopping|waiting|blocked)\b|\bi (?:stopped|paused|defaulted)\b"
    r"|\bi put it\b.* for now\b",
    r"\b(?:mình|tôi|em) (?:tạm )?(?:dừng|mặc định)\b",
    rf"\b(?:(?:cho )?(?:đến|tới) khi|until|once|unless|trừ khi) {YOU}\b|\b{YOU} (?:choose|pick|chọn)\b")))
# the line above a list of questions: they are put to Ve / they are content (an FAQ, test names, sample prompts)
ASK_INTRO = re.compile(rf"\b(?:questions? for you|cần (?:{YOU}|hỏi)|muốn hỏi|hỏi {YOU}|needs? you|from you|cho {YOU}"
                       rf"|you (?:to|need)|(?:\d+|one|two|three|four|five|a few|some|my|một|hai|ba|bốn|năm|vài"
                       r"|mấy) (?:\w+ )?(?:questions?|câu(?: hỏi)?))"
                       r"\W*$")
CONTENT = re.compile(r"\b(?:faq|readme|tests?|cases?|checks?|covers?|covered|answers?|answered|added|samples?"
                     r"|examples?|prompts?|says?"
                     r"|shows?|asked|labels?|mẫu|ví dụ|đã|trả lời|kiểm tra|thêm|câu lệnh|nhãn)\b")
FAQ = re.compile(r"\bfaq\b|\bfrequently asked\b|\bcâu hỏi thường gặp\b")
WHY = re.compile(r"(?:why|how|vì sao|tại sao|sao|làm sao)\b")
OPEN_INTRO = re.compile(r"\b(?:open|left|next|remaining|todo|questions?|còn|tiếp|câu hỏi|decisions?)\b")


def _units(text, size=SCAN_MAX):
    """The end of `text` as [[paragraph number, is a list item, its lower-case text, its indent, does a block follow]]:
    wrapped lines joined; code blocks, tables and block quotes ("block"), inline code, quoted text and URLs are out."""
    out, fence, para = [], None, 0
    lines = []
    for ln in text.splitlines():
        m = FENCE.match(ln)
        if fence:
            if m and m.group(1).startswith(fence) and not ln[m.end():].strip():
                fence = None
        elif m:
            fence = m.group(1)
            lines.append(None)
        elif ln.lstrip()[:1] in (">", "|"):
            lines.append(None)
        else:
            lines.append(ln)
    for ln in reversed(lines):                          # the last `size` characters, whole lines
        size -= len(ln or "") + 1
        out.append(ln and ln[-SCAN_MAX:])
        if size < 0:
            break
    lines, out = out[::-1], []
    joined = False                                      # does the next line continue the last unit?
    for ln in lines:
        if ln is None:
            joined = False
            if out:
                out[-1][4] = True
            continue
        ln = DROP.sub("§", ln)
        if not ln.strip():
            para, joined = para + 1, False
            continue
        item, head = ITEM.match(ln), re.match(r"\s{0,3}#{1,6} ", ln)
        body = unicodedata.normalize("NFC", ln).lower().replace("tuỳ", "tùy").replace("’", "'")
        body = re.sub(r"[*_]{1,3}(?=\S)|(?<=\S)[*_]{1,3}", "", body).strip()
        if joined and not item and not head:
            out[-1][2] += " " + body
        else:
            body = re.sub(r"^#+ ", "", body)
            out.append([para, bool(item), body + ":" if head and body[-1:].isalnum() else body,
                        len(ln) - len(ln.lstrip()), False])
        joined = not head and not body.endswith(":")
    return out


def _cue(rx, sentence, below=""):
    """Does `rx` match `sentence` with no negation, condition, past or "later" around it? `below`: the next unit."""
    for m in rx.finditer(sentence):
        before, after = sentence[:m.start()][-200:], sentence[m.end():]
        clause = CLAUSE.split(before)[-1]
        if NOT_NOW.search(clause[-30:]) or NOTHING.search(clause) or NONE_AFTER.match(after) or DESCRIBES.search(clause):
            continue
        if rx is WEAK and (RELATIVE.search(clause) or RULE.search(sentence)) or FOR_LATER.match(sentence):
            continue
        if not after.strip(" :*") and NONE_ITEM.match(below):
            continue
        verb = WAITS_BEFORE.search(before)               # "xin" + "bạn chọn": the verb is Claude's, the cue Ve's
        before = before[:verb.start()] if verb else before
        if (verb or WAITS.match(m.group())) and (THEN.search(before) or LATER.search(before)
                                                      or WILL.search(before) and LATER_AFTER.match(after)):
            continue
        return True
    return False


def _waits_or_requests(sentence):
    """Does `sentence` say the work goes on when Ve chooses, or ask him to send something / to say go?"""
    if ON_CHOICE.search(sentence) and not RULE.search(sentence) \
            and not re.search(r"\b(?:yesterday|hôm qua|whenever)\b", sentence):
        return True
    return not COURTESY.search(re.sub(r"\([^()]*\)", "", sentence)) \
        and (_cue(SUPPLY, sentence) or not OFFER.search(sentence) and _cue(GO, sentence))


def _nested_choice(units, i, sentence):
    """Does list item `i`, whose last sentence is `sentence`, put a choice to Ve, its options in the items below it?"""
    m = NESTED.search(sentence)
    if not m or PAST.search(sentence) or NOT_NESTED.search(sentence[:m.end()]):
        return False
    options = []
    for _, item, body, indent, _ in units[i + 1:i + 40]:   # deeper items, or (a), (b) at the same depth
        if indent <= units[i][3] and not (item and LABEL.match(body)):
            break
        if item:
            options.append((indent, body))
    if len(options) < 2:
        return False
    labels = [LABEL.match(body) for _, body in options]
    labels = [x.group(1) for x in labels if x]
    if options[0][0] <= units[i][3] and not (labels[0] in "a1" and {"b", "2"} & set(labels)):
        return False
    return not m.group("can") or any(MY_PICK.search(body) for _, body in options)


def _list(units, i):
    """The list of item `i`: (the last sentence of the line that opens it or "", its items at that depth)."""
    depth, items, intro = units[i][3], [i], ""
    for j in range(i - 1, max(-1, i - 60), -1):
        if units[j][3] < depth or not units[j][1] and units[j][3] == depth:
            intro = SENTENCE.split(units[j][2][-500:])[-1]
            break
        if units[j][1] and units[j][3] == depth:
            items.append(j)
    for j in range(i + 1, min(len(units), i + 60)):
        if units[j][3] < depth or not units[j][1] and units[j][3] == depth:
            break
        if units[j][1] and units[j][3] == depth:
            items.append(j)
    return (intro if intro.endswith(":") else ""), items


def _question(units, i, parts, k):
    """Is sentence `k` of unit `i` (its sentences: `parts`), a question, put to Ve, and not answered by what follows?"""
    sentence, (_, item, _, _, block) = parts[k], units[i]
    rest = [p for p in parts[k + 1:k + 6] if re.search(r"\w|§", p)]
    below = units[i + 1] if i + 1 < len(units) else None
    put = False
    if item:
        intro, items = _list(units, i)
        put = bool(ASK_INTRO.search(intro)) and not PAST.search(intro)
        if not rest and re.search(r"\b(?:open|remaining|my) questions?:$|\bcâu hỏi (?:còn )?(?:mở|lại)?:$", intro):
            return True
        if intro and not put:
            only = all(CLOSING.search(SENTENCE.split(units[j][2][:500])[0]) for j in items)
            request = REQUEST.search(sentence) is not None
            proposed = any(PROPOSAL.search(p) for p in rest)
            if CONTENT.search(intro):                   # "Next (đã xếp thứ tự):" may still hold a step put to Ve
                if only or FAQ.search(intro) or not (request or proposed):
                    return False
            elif only and not OPEN_INTRO.search(intro) and not (len(items) == 1 and request) \
                    and not proposed:
                return False                            # nothing but questions under a line that asks nothing: content
    if not rest and not below and not block:
        return True
    if REPORTED.search(sentence):
        return False
    if i and units[i - 1][2].endswith(":") and FAQ.search(units[i - 1][2]):
        return False
    if below and not below[1]:
        rest += SENTENCE.split(below[2][:1000])[:4]
    follow = rest[0] if rest else ""
    if ANSWERED.match(follow):
        return False
    if not WHY.match(sentence) and any(OPEN.search(p) for p in rest):
        return True
    if EITHER.search(sentence) and any(CHOSEN.search(p) for p in rest):
        return False
    if put or REQUEST.search(sentence) or not rest and below and below[1] and OPTIONS_Q.search(sentence):
        return True
    return not ASKING_WORD.match(sentence) and not SETTLED.match(follow) and any(PROPOSAL.search(p) for p in rest)


def plain_question(text):
    """Does the end of `text` (its last two prose paragraphs and the lists around them) ask Ve something?"""
    units = _units(text or "")
    prose = sorted({u[0] for u in units if not u[1]})[-2:]
    first = prose[0] if prose else 0
    for i, (para, item, body, _, _) in enumerate(units):
        if para < first:
            continue
        near = [True, True] in ([u[1] for u in units[i + 1:i + 3]], [u[1] for u in units[max(0, i - 2):i]])
        if not item and near and _cue(NEEDS_YOU, SENTENCE.split(body)[-1]) \
                and any(u[1] and DECISION.match(u[2]) for u in units[i + 1:]):
            return True
        below = units[i + 1][2] if i + 1 < len(units) else ""
        parts = SENTENCE.split(re.sub(r"^(?:[-+•] +)?(?:\(?(?:\d{1,2}|[a-h])[.)] +)?", "", body))
        for k, sentence in enumerate(parts):
            sentence = parts[k] = sentence.lstrip("([ ")
            last = k + 1 == len(parts)
            if CLOSING.search(sentence[-60:]):
                if _question(units, i, parts, k):
                    return True
                continue
            size = len(sentence.rstrip(" .:;"))
            held = WITHHELD.search(sentence)
            held = held and not (STANDING.search(sentence) or DESCRIBES.search(sentence[:held.start()]))
            if item and len(parts) == 1 and any(m.end() - m.start() >= size
                                                for rx in (STRONG, WITHHELD) for m in rx.finditer(sentence)):
                continue                                # nothing but the phrase: a state or a label in a list
            if held or _cue(STRONG, sentence, below if last else "") or _waits_or_requests(sentence) \
                    or not INDIRECT.search(sentence) and _cue(WHETHER, sentence):
                return True
            if item and last and _nested_choice(units, i, sentence):
                return True
            if not item and not PAST.search(sentence) and (near or ALTERNATIVES.search(sentence)) \
                    and _cue(WEAK, sentence, below if last else ""):
                return True
    return False
