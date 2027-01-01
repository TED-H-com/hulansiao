"""Word lists and patterns used by the social_guru detectors (Chinese and English).

Patterns run on the original text so that match offsets stay valid for TextSpanAnchors; they
accept both full-width and half-width punctuation instead of normalising first.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Final

_I = re.IGNORECASE

# --------------------------------------------------------------------------- badges

#: Words that label a picture as not showing real data. A badge token consists of these only.
_BADGE_WORDS: Final = (
    "示意圖|示意|示範|範例|範本|樣本|演示|測試資料|測試數據|假資料|假數據|模擬資料|模擬數據|"
    "demo|mockup|mock|placeholder|sampledata|sample|dummydata|dummy|testdata|fakedata|"
    "illustrative|forillustrationonly|forillustration|illustrationonly"
)
_BADGE_TOKEN: Final = re.compile(rf"^(?:{_BADGE_WORDS})+$")
_BADGE_SEPARATORS: Final = re.compile(
    r"[\s()（）\[\]【】「」『』<>《》:：·・\-–—_.,，。!！*#|/\\]+"
)
LOREM: Final = re.compile(r"lorem\s+ipsum", _I)


def badge_kind(text: str) -> str | None:
    """'badge' when the text is only demo/sample wording, 'lorem' for filler text, else None."""
    if LOREM.search(text):
        return "lorem"
    squeezed = _BADGE_SEPARATORS.sub("", unicodedata.normalize("NFKC", text)).casefold()
    if squeezed and _BADGE_TOKEN.match(squeezed):
        return "badge"
    return None


# --------------------------------------------------------------------------- KPI widgets

KPI_WORD: Final = re.compile(
    r"營收|營業額|收入|業績|訂單|成交|轉換率|轉化率|滿意度|成長率?|增長率?|毛利率?|淨利|獲利|"
    r"用戶數?|會員數?|客戶數|留存率?|回購率|點擊率|觸及|曝光|流量|"
    r"(?<![A-Za-z])(?:DAU|MAU|ARR|MRR|GMV|ROI|ROAS|CAC|LTV|NPS|CSAT|KPI|revenue|sales|orders?|"
    r"conversions?|users|customers|growth|retention|churn|profit|margin|satisfaction|signups?|"
    r"leads|traffic|uptime)(?![A-Za-z])",
    _I,
)
KPI_NUMBER: Final = re.compile(
    r"(?:NT\$|US\$|NTD|USD|[$¥€£])\s*\d|\d\s*(?:%|％)|\d{1,3}(?:,\d{3})+|"
    r"\d(?:\.\d+)?\s*(?:[KMB](?![A-Za-z])|萬|億)",
)


def is_kpi_text(text: str) -> bool:
    return KPI_WORD.search(text) is not None or KPI_NUMBER.search(text) is not None


# --------------------------------------------------------------------------- roles

#: Officer roles compared for persona mismatches. Vice and former holders are excluded.
OFFICER_ROLES: Final[dict[str, str]] = {
    "chairman": r"董事長|董座|(?:Chairman|Chairwoman|Chairperson)(?![a-z])",
    "chief executive": r"執行長|(?<![A-Za-z])CEO(?![A-Za-z])|Chief Executive Officer",
    "general manager": r"總經理|General Manager",
    "responsible person": r"負責人",
}
OFFICER_ROLE_LABELS: Final[dict[str, str]] = {
    "chairman": "董事長 / Chairman",
    "chief executive": "執行長 / CEO",
    "general manager": "總經理 / General Manager",
    "responsible person": "負責人",
}
NOT_CURRENT_OFFICER: Final = re.compile(
    r"(?:副|前|代理|榮譽|vice|deputy|former|ex-|acting)\s*$", _I
)

_SURNAMES: Final = (
    "歐陽|司馬|諸葛|上官|張簡|范姜|"
    "[陳林黃張李王吳劉蔡楊許鄭謝郭洪曾邱廖賴周徐蘇葉莊呂江何蕭羅高簡朱鍾施游詹沈彭胡余盧潘顏梁"
    "趙柯翁魏孫戴范宋方鄧杜傅侯曹薛丁卓阮馬董溫唐藍石蔣古紀姚連馮歐程湯黎田康姜汪白鄒尤巫鐘涂"
    "龔嚴韓袁金童陸夏柳邵錢伍倪于譚駱熊任甘秦顧毛章史官萬俞雷粘饒陈黄张刘杨许郑谢叶庄吕萧罗钟"
    "苏赖邓卢颜赵孙冯欧汤邹龚严韩陆钱谭骆顾]"
)
HAN_NAME: Final = re.compile(rf"(?:{_SURNAMES})[一-鿿]{{1,2}}")
#: Characters that end a Chinese name when a greedy match ran into the next word.
NAME_STOP_CHARS: Final = frozenset(
    "說表是的在和與也今將已於為指稱談帶親本這那自們及等曾則就都又再並向對從把被讓給跟替同"
)
LATIN_NAME: Final = re.compile(r"[A-Z][a-z]+(?:[- ][A-Z][a-z]+){0,2}")
LATIN_NOT_NAMES: Final = frozenset(
    {
        "the", "our", "your", "his", "her", "their", "my", "company", "group", "board",
        "former", "vice", "deputy", "acting", "executive", "founder", "co", "president",
        "mr", "ms", "mrs", "dr", "chairman", "chairwoman", "chairperson", "ceo", "general",
        "manager", "ai", "team",
    }
)  # fmt: skip
FIRST_PERSON_ROLE: Final = re.compile(
    r"(?:我是|我就是|本人(?:是|擔任)?|身為|作為|我擔任)(?:[^，。！？,.!?\n]{0,20}?的)?\s*"
    r"|(?<![A-Za-z])(?:I am|I'm|as)\s+(?:the\s+)?(?:[A-Z][\w-]*\s+){0,3}",
)

# --------------------------------------------------------------------------- staffing words

#: Departments and job titles an org chart gives to its boxes.
STAFF_ROLE: Final = re.compile(
    r"部門|事業部|[一-鿿]{1,4}部(?![一-鿿])|[一-鿿]{1,4}組(?![一-鿿])|"
    r"中心|團隊|小組|經理|主管|總監|專員|員工|同事|助理|秘書|工程師|設計師|分析師|編輯|小編|客服|"
    r"業務|行銷|財務|會計|人資|法務|研發|採購|營運|"
    r"(?<![A-Za-z])(?:Department|Dept|Team|Manager|Head|Director|Lead|Officer|Employee|Staff|"
    r"Assistant|Engineer|Designer|Analyst|Editor|Specialist|Intern|VP)s?(?![A-Za-z])",
    _I,
)

# --------------------------------------------------------------------------- claims about work

#: Cues that a sentence describes a tool doing work now (needed for retired-tool findings).
WORK_CUE: Final = re.compile(
    r"自動|自主|無人|全天候|每天|每日|天天|每晚|每週|半夜|幫我|替我|負責|擔任|管理|寫程式|寫\s*code|"
    r"開發|部署|上線|提交|修\s*bug|回覆|處理|執行|值班|上班|工作|員工|同事|經理|主管|部門|助理|"
    r"(?<![A-Za-z])(?:autonom\w*|automatic\w*|daily|nightly|every\s+(?:day|night|morning)|24/7|"
    r"writes?|codes?|ships?|deploys?|commits?|fixes|handles?|runs?|running|works?|manages?|"
    r"builds?|reviews?|employees?|managers?|team|department|assistants?|staff|workers?)(?![A-Za-z])",
    _I,
)
PAST_CUE: Final = re.compile(
    r"以前|過去|曾經|去年|前年|當年|那時|早期|(?<![A-Za-z])(?:used to|previously|last year|"
    r"back in|formerly)(?![A-Za-z])",
    _I,
)
#: Cues that a sentence reports a service ending (read-only, shut down, discontinued). Such a
#: sentence agrees with the vendor's notice. Words guru posts also use for their own feats
#: (關閉 issue, 淘汰工程師, "no longer need") count only in their service-ending forms.
RETIREMENT_CUE: Final = re.compile(
    r"唯讀|(?:停止|終止|結束)(?:服務|營運|運作|支援)|不再(?:提供|支援|服務|營運|運作)|停用|停運|"
    r"下架|收掉|退場|熄燈|關站|(?:已經?|即將|宣布|正式|被)關閉|關閉服務|(?:被|遭|已)淘汰|"
    r"(?<![A-Za-z])(?:read[- ]?only|shut(?:s|ting)?\s+down|shutdown|sunset\w*|discontinu\w*|"
    r"deprecat\w*|retir\w*|wind(?:s|ing)?\s+down|wound\s+down|end[- ]of[- ]life|"
    r"stop(?:s|ped|ping)?\s+serving|"
    r"no\s+longer\s+(?:available|supported|offered|works?|working|runs?|running|usable|use|"
    r"using))(?![A-Za-z])",
    _I,
)

CAPABILITY_CUES: Final[dict[str, re.Pattern[str]]] = {
    "orchestrate_agents": re.compile(
        r"管理(?:所有|全部|其他|整個|每個)?\s*(?:的\s*)?(?:AI|員工|代理|團隊|同事|部門)|指揮|調度|"
        r"分派|派工|指派|協調(?:所有|其他)|統籌|帶領(?:所有|其他)?|"
        r"(?<![A-Za-z])(?:orchestrat\w*|delegat\w*|supervis\w*|"
        r"manag\w*\s+(?:all|the\s+other|other|every)\s+(?:AIs?|agents?|employees?|bots?)|"
        r"coordinat\w*\s+(?:the\s+)?(?:other\s+)?(?:agents?|AIs?|bots?))(?![A-Za-z])",
        _I,
    ),
    "unattended_operation": re.compile(
        r"自動|自主|全自動|無人|不用(?:人|我)|全天候|24\s*(?:小時|h(?![A-Za-z])|/\s*7)|每天|每日|天天|"
        r"半夜|睡覺時|(?<![A-Za-z])(?:autonom\w*|automatic\w*|on\s+its\s+own|unattended|"
        r"around\s+the\s+clock|every\s+(?:day|night|morning)|daily|nightly|while\s+I\s+sleep|"
        r"hands[- ]free)(?![A-Za-z])",
        _I,
    ),
    "public_api": re.compile(
        r"串接|介接|(?<![A-Za-z])(?:API|webhooks?|SDK|programmatic\w*)(?![A-Za-z])", _I
    ),
    "scheduled_runs": re.compile(
        r"排程|定時|(?<![A-Za-z])(?:cron|schedul\w*|every\s+hour)(?![A-Za-z])", _I
    ),
}

# --------------------------------------------------------------------------- rhetoric

ENGAGEMENT_BAIT: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("comment +1", re.compile(r"留言\s*[+＋]\s*1|(?<![A-Za-z])comment\s+[+]1", _I)),
    (
        "comment a keyword to receive",
        re.compile(
            r"留言\s*[「『“\"']?[^」』”\"'\s，。]{1,12}[」』”\"']?\s*+(?:我|就|即可|馬上)?\s*"
            r"(?:私訊|傳|送|給|領|拿|索取)|"
            r"(?<![A-Za-z])comment\s+[\"“']?\w{1,20}[\"”']?\s+(?:below\s+)?"
            r"(?:to\s+(?:get|receive)|and\s+I(?:'ll|\s+will)\s+(?:send|DM))",
            _I,
        ),
    ),
    ("private message offer", re.compile(r"私訊(?:我|你|您|領取|索取)|(?<![A-Za-z])DM\s+me", _I)),
    ("comment to claim", re.compile(r"留言(?:拿|領|索取|就送|免費)", _I)),
    (
        "share or tag to unlock",
        re.compile(
            r"(?:分享|轉發|標記|tag)\s*+\d*+\s*+(?:位|個)?\s*(?:朋友|好友)|"
            r"(?<![A-Za-z])tag\s+(?:a|\d+)\s+friends?|like\s+(?:and|&)\s+(?:share|comment)",
            _I,
        ),
    ),
    ("limited-time freebie", re.compile(r"限時(?:免費|領取|送)|前\s*\d+\s*(?:名|位)", _I)),
)

# Start once per numeric run. Also keep the zero in "10 名員工" from matching
# a claim of zero human employees.
_HAN_COUNT: Final = r"[一二兩三四五六七八九十]"
WORKFORCE_CLAIM: Final = re.compile(
    rf"(?:(?<!\d)\d++|(?<!{_HAN_COUNT}){_HAN_COUNT}++)\s*+(?:個|位|名|隻)?\s*AI\s*"
    r"(?:員工|同事|代理|助理|夥伴|agents?|employees?|workers?|staff)|"
    r"零(?:真人|人類|員工|人力)|(?<![\d.．])0\s*+(?:個|位|名)?\s*(?:真人|人類|員工)|"
    r"沒有(?:任何)?(?:真人|人類)?員工|無人(?:公司|企業)|"
    r"全自動(?:公司|經營|營運)|AI\s*(?:自動)?(?:經營|營運)(?:整間)?公司|"
    r"(?<![A-Za-z])(?:zero[- ]human|no\s+humans?|zero\s+employees|"
    r"without\s+(?:any\s+)?(?:humans?|employees)|fully\s+autonomous\s+(?:company|business)|"
    r"AI[- ]run\s+(?:company|business))(?![A-Za-z])",
    _I,
)

#: Things a reader can open to check the work: code, demos, invoices, sourced figures.
ARTIFACT_CUE: Final = re.compile(
    r"github\.com|gitlab\.com|huggingface\.co|原始碼|開源|發票|收據|財報|資料來源|數據來源|"
    r"(?<![A-Za-z])(?:repo(?:sitory)?|source\s+code|invoice|receipt|audited|"
    r"commit\s+[0-9a-f]{7,40})(?![A-Za-z])",
    _I,
)
URL: Final = re.compile(r"https?://[^\s<>()\"'，。、！？「」]+", _I)

# --------------------------------------------------------------------------- animation states

BLOCKED_STATE: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    (
        "waiting for approval",
        re.compile(
            r"(?<![A-Za-z])(?:waiting|awaiting|pending)\s+(?:for\s+)?(?:approval|review|"
            r"confirmation|input|a\s+human|human)|needs?\s+approval|approval\s+(?:required|"
            r"needed|pending)|等待(?:審核|核准|批准|確認|人工|回覆)|待(?:審核|核准|批准|確認)|審核中",
            _I,
        ),
    ),
    (
        "rate limited",
        re.compile(
            r"rate[\s-]?limit(?:ed)?|too\s+many\s+requests|quota\s+(?:exceeded|reached)|"
            r"usage\s+limit|額度已用|請求過多|速率限制|(?:HTTP|error|錯誤)\s*:?\s*429",
            _I,
        ),
    ),
    (
        "error",
        re.compile(
            r"(?<![A-Za-z])(?:error|failed|failure|exception|timed?\s*out|timeout|crash(?:ed)?)"
            r"(?![A-Za-z])|錯誤|失敗|逾時|超時|當機",
            _I,
        ),
    ),
    ("placeholder text", LOREM),
)
BARE_429: Final = re.compile(r"^\W*429\W*$")
PROGRESS: Final = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*(?:%|％)")
COUNTER_LABEL: Final = re.compile(
    r"(?:tasks?\s+(?:completed|done|finished)|completed|done|已完成|完成(?:任務)?|任務完成)"
    r"\s*[:：]?\s*(\d+)",
    _I,
)
