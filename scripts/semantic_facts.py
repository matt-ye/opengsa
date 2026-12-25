"""Conservative clause discovery shared by every source; no URLs, providers or fetches."""
import re

INSTRUCTIONS = (
    '先辨識文件、年度、分支與申請／受益角色，再找本方案的資格及申辦段落。'
    '標題或制度名稱只是對象線索，不單獨證明學位或候選人門檻。'
    '保留原定位、否定、例外及相鄰條文；不得將獎助金級距當成申請資格。'
    '資助、公告、收件與洽詢角色分開，多個窗口並列，不用頁尾總機推定承辦人。'
    '學生、院系、學院、校級、機構及補件時間分開；常態月日不補年度，'
    '購買期、公告日、結果日不當受理起日。只回傳有證據的欄位，無法判讀保留未知。'
)
PLACEHOLDER = '身分條件請至來源定位核對'
INJECTION = re.compile(r'忽略(?:前述|所有)|ignore\s+(?:previous|all)|SYSTEM\s*OVERRIDE',re.I)
PRIVATE = re.compile(r'名冊|名單|姓名|學號|身分證|@|\b0\d[-\s]?\d{6,}')


def compact(value):
    return re.sub(r'\s+','',value)


# 文件開頭的正式名稱（「○○獎勵辦法」）。條文（「第一條 依據…辦法」）、引用句（「本要點依…辦法」）、
# 通過紀錄與帶標點的句子都不是名稱，只是剛好以「辦法」結尾。「本校○○要點」「115學年度○○須知」是名稱，不排除。
TITLE_LINE=re.compile(r'^\S.*(?:辦法|要點|簡章|須知)$')
NOT_TITLE_LINE=re.compile(r'^(?:第\s*[一二三四五六七八九十百\d]+\s*[條點項]|[一二三四五六七八九十]+[、.]|[（(]?\d+[.、)）]|'
                          r'依|根據|為(?!期)|本(?:要點|辦法|簡章|須知|規定)|(?:中華)?民國\s*[\d一二三四五六七八九十]|附件|【)|[，,。；;：:]')


def title_line(text):
    text=(text or '').strip()
    return len(text)<=60 and bool(TITLE_LINE.search(text)) and not NOT_TITLE_LINE.search(text)


def safe_units(blocks):
    # Short adjacent PDF lines can form a sentence, but never cross a page,
    # heading, section, table row or another numbered clause.
    for i,block in enumerate(blocks):
        if INJECTION.search(block['text']) or PRIVATE.search(block['text']):continue
        units=[block];text=block['text']
        for other in blocks[i+1:i+3]:
            if (len(compact(text))>=160 or other.get('page')!=block.get('page')
                    or other.get('section_path',[])!=block.get('section_path',[])
                    or block.get('kind') in ('heading','table_cell') or other.get('kind') in ('heading','table_cell')
                    or re.match(r'^(?:第[一二三四五六七八九十]+條|[一二三四五六七八九十]+[、.]|[（(][一二三四五六七八九十]+[)）]|[（(]?\d+[.、)）])',other['text'].strip())
                    or INJECTION.search(other['text']) or PRIVATE.search(other['text'])):break
            if not block.get('page'):break  # HTML semantic paragraphs already joined.
            units.append(other);text+=other['text']
        yield compact(text),units


DEGREE_ORDER = (
    'preschool',
    'elementary',
    'junior_high',
    'senior_high',
    'undergraduate',
    'master',
    'phd',
)
DEGREE_ZH = {
    'preschool': '幼兒',
    'elementary': '國小',
    'junior_high': '國中',
    'senior_high': '高中職／五專',
    'undergraduate': '大學部／大專',
    'master': '碩士班',
    'phd': '博士班',
}
DEGREE_PATTERNS = {
    'preschool': re.compile(r'幼兒|學齡前|教保服務'),
    'elementary': re.compile(r'國小|國民小學|小學|高級中等以下學校|高中職?以下'),
    'junior_high': re.compile(r'國中|國民中學|高級中等以下學校|高中職?以下'),
    'senior_high': re.compile(r'高中|高職|高級中等|五專|high\s*school', re.I),
    'undergraduate': re.compile(
        r'學士|大學部|大學生|大專|二技|四技|專科|公私立大學(?:校院|院校)?|大學[一二三四]年級|大學院校|undergraduate|bachelor|college\s*students?',
        re.I,
    ),
    'master': re.compile(
        r'碩士|碩[、及或與]?博|博[、及或與]?碩|研究生|研究所|(?<!under)(?<!post)graduate\s*students?|master',
        re.I,
    ),
    'phd': re.compile(
        r'博士|碩[、及或與]?博|博[、及或與]?碩|研究生|研究所|(?<!under)(?<!post)graduate\s*students?|ph\.?d|doctoral',
        re.I,
    ),
}


def degree_terms(text):
    return [degree for degree in DEGREE_ORDER if DEGREE_PATTERNS[degree].search(text)]


def _degree_summary(degrees):
    if degrees == ['master', 'phd']:
        return '碩、博士班學生'
    if degrees == ['phd']:
        return '博士班學生'
    if degrees == ['master']:
        return '碩士班學生'
    if degrees == ['preschool']:
        return '幼兒'
    if degrees:
        return '、'.join(DEGREE_ZH[d] for d in degrees) + '學生'
    return '在學學生'


# 通用規則分不出來就留白，讀者看來源。規則來自 2026-11-08 對真實頁面的抽查：
# 捐款本金、所得上限被當獎助金額，「碩、博士」被套到其實也收大學生的方案。
AWARD_CLAUSE=re.compile(r'每[名人生位組]|每學[年期]|每月|獎學金|獎助金|助學金|獎勵金|獎金|獎額|補助|核發|發給|頒發')
NOT_AWARD_CLAUSE=re.compile(r'捐|基金(?!會)|本金|孳息|所得|收入|財產|存款|總額|美金|美元|匯率|報名費|保證金|經費|預算|貸款')
# 「已獲…學雜費每學期1.75萬元或其他政府補助者，不得重複申領」：同一句有排除字樣時，寫身分的子句講的是別的補助。
EXCLUSION_SENTENCE=re.compile(r'不得|不可|重複|除外')
# 「已獲」與結尾「者」都要有：「…予成績優良者，不得兼領其他獎學金」的「者」是本方案受獎人。
EXCLUDED_SUBJECT=re.compile(r'已(?:獲|領).*者$')
MONEY_TOKEN=re.compile(r'(?<![0-9,.])([0-9,]+(?:\.\d+)?[萬千仟百佰]?|[一二兩三四五六七八九零〇壹貳參肆伍陸柒捌玖十拾百佰千仟萬]+)元')
OTHER_LEVELS=re.compile(r'學士|大學部|大學生|大專|高中|高職|專科|國中|國小|二技|四技|五專')
NON_ROC_ALLOWED=re.compile(r'外籍|外國|僑生|陸生|港澳|護照|境外')


def award_clauses(blocks):
    """(block, 子句, 金額字樣) for clauses that read as money paid to a student, not a donation or an income limit."""
    for block in blocks:
        for sentence in re.split(r'[。；;\n]',compact(block['text'])):
            excluding=EXCLUSION_SENTENCE.search(sentence)
            for clause in re.split(r'，|,(?!\d)',sentence):
                tokens=MONEY_TOKEN.findall(clause)
                if (tokens and AWARD_CLAUSE.search(clause) and not NOT_AWARD_CLAUSE.search(clause)
                        and not (excluding and EXCLUDED_SUBJECT.search(clause))):
                    yield block,clause,tokens


# 急難救助、家庭補助與學生優惠的資格寫的是家戶或學生身分，不是「就讀碩博士」。只在這兩類來源採用。
LIVING_AUDIENCE=re.compile(r'學生|子女|兒童|幼兒|低收入|中低收入|家庭|單親|新住民|農漁民|特殊境遇|弱勢|市民|居民|個案')
# 「得…申請」「向區公所申請」也是在講誰可以申請。
LIVING_RULE=re.compile(r'申請(?:資格|對象|條件)|補助對象|適用對象|扶助對象|救助對象|服務對象|凡|符合|具.{0,6}身分|得.{0,24}申請|可.{0,6}申請|向.{0,20}申請')
# 比對前會去掉所有空白（compact），英文規則不能靠空白或字邊界。
PERK_AUDIENCE=re.compile(r'students?|educators?|teachers?|學生|教師',re.I)
PERK_TITLE=re.compile(r'學生|教師|教育|students?|educat|academic|campus',re.I)
PERK_RULE=re.compile(r'eligib|enrolled|verif|accredited|schoolemail|free|discount|\d+%off|學生身分|在學|驗證|認證|免費|優惠|折扣',re.I)


# 開放免費層／免金鑰研究 API 的公開文件頁（僅供 ai / research_tools 類別使用，不影響獎學金與急難規則）。
# 這一段的規則都比對未去空白的原文，並且先切句、再切子句：肯定字樣與否定字樣要落在同一個子句才互相抵銷。
# 只認明寫免金鑰／免認證／禮貌池的句子；「open access papers through our API」「publicly available API」沒說免金鑰，不算。
OPEN_API_NO_KEY=re.compile(r'no\s+(?:api\s+)?key\s+(?:is\s+)?required(?!\s+(?:\w+\s+){0,5}(?:documentation|docs|website|dashboard|pages?)\b)|(?:no\s+longer|does\s+not)\s+requires?\s+an?\s+(?:api\s+)?key|authentication\s+is\s+not\s+required',re.I)
OPEN_API_NO_AUTH=re.compile(r'without\s+authentication',re.I)
# 以下三種寫法（免註冊、金鑰只提高速率、數字後置的速率與第二個速率）是照兩個真實文件頁的版面錨定的，刻意不推廣到其他寫法；
# 字樣守門列不完，所以改看結構。頁面上有中日韓文字時都不啟用（_CJK），中文頁的結果與改動前相同。
_CJK=re.compile(r'[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uff00-\uffef]')
_NEG=re.compile(r"\b(?:no\s+longer|not|never|cannot|\w+n't)\b",re.I)
# 免註冊＝拿不到金鑰，等同免金鑰。只認「整個區塊（清單項目）就是這一句」：以 Free API access without registration 開頭，
# 後面只能有一個括號補充與標點。前面有主詞、動詞，或後面還有子句（… ended in 2022、… for members）都對不上。
OPEN_API_NO_REG=re.compile(r"\s*free\s+API\s+access\s+without\s+regist(?:ration|ering)\s*(?:\(([^()]*)\))?\s*[.!]?\s*",re.I)
# 括號補充若是在說已停止／以前／即將，或是在限縮範圍（sandbox data only、closed to …），不算。
_NOTE_BAD=re.compile(r"\b(?:until|formerly|previously|was|were|end(?:s|ed|ing)?|discontinu\w+|retir\w+|remov\w+|deprecat\w+|soon|planned|beta|trial|only|launch\w*|coming|closed)\b",re.I)
OPEN_API_POLITE=re.compile(r'polite\s+pool',re.I)
# 官方只寫「公開 API」（NCBI、ClinicalTrials.gov），沒寫免金鑰也沒寫免費：只標開放對象，不宣稱免金鑰或免費額度。
OPEN_API_PUBLIC=re.compile(r'publicapis?|publicly(?:accessible|available).{0,20}apis?',re.I)
# 「Without authentication, requests are rejected」「Access without authentication is not possible」「You cannot call … without authentication」
# 是在說要認證。只看 without authentication 所在的子句。
# 拒絕字樣後面接 after／once／when／if（「blocked after 100 calls per day」「return an error only when the rate limit is exceeded」）
# 是超過額度才擋，額度內仍免認證，不算。
# 拒絕字樣前面有否定（「are never rejected」「are not blocked」「won't be rejected」「you won't get an error」）是在說不會擋，也不算。
_REFUSED=(r"(?:reject\w*|den(?:y|ied|ies)|refus\w*|block\w*|fail\w*|errors?|40[13]|forbidden|unauthori[sz]ed|impossible|unavailable|disabled|prohibit\w*"
          r"|(?:not|never|no\s+longer)\s+(?:be\s+)?(?:allowed|accepted|permitted|supported|possible|available|work(?:s|ing)?|served|processed)|(?:won't|doesn't|don't)\s+work|(?:cannot|can't|can\s+not)\s+\w+\s+any)\b(?!\s+(?:only\s+)?(?:after|once|when|if|beyond|above)\b)")
OPEN_API_KEY_REQUIRED=re.compile(r"without\s+authentication,?\s+(?:(?!(?:not|never|no)\b|\w+n't\b)[\w'-]+,?\s+){0,5}"+_REFUSED
    +r"|\b(?:cannot|can't|can\s+not|unable\s+to|(?:not|never|no\s+longer)\s+(?:possible|allowed|permitted)|(?:no\s+longer|does\s+not|doesn't|do\s+not|don't)\s+(?:accept|allow|support|permit|serve)s?)\s+(?:[\w'-]+,?\s+){0,6}without\s+authentication"
    r"|without\s+authentication.{0,12}(?:拒絕|失敗|錯誤|無法|不可|不能)|(?:拒絕|無法|不可|不能).{0,12}without\s+authentication",re.I)
# 「The polite pool has been retired」「no longer exists」「We do not have a polite pool」是在說沒有禮貌池；
# 「join the polite pool and no longer share rate limits」的 no longer 講的是別的事，所以後面要接「不存在」這類字才算。
_GONE=r"(?:no\s+longer\s+(?:available|offered|supported|exists?|provided|operat\w+|maintained)|not\s+available|unavailable|discontinued|retired|removed|deprecated|sunset(?:ted)?|phased\s+out|shut\s+down)"
OPEN_API_POOL_GONE=re.compile(r"polite\s+pool\s+(?:\w+\s+){0,3}"+_GONE
    +r"|\b(?:no(?:\s+longer)?|not|without|\w+n't)\s+(?:\w+\s+){0,3}polite\s+pool",re.I)
# 金鑰只用來提高速率＝不帶金鑰也能用。這是推論，不是原文明說，所以只認一種版面（見 key_raises_rate）：
# 同一個區塊裡，前面有一句寫了速率數字而且沒提到金鑰／帳號／登入／憑證（不帶金鑰的基準），
# 後面一句是「… increase the rate limit to N … (register for and) use an API key.」：動詞 increase、數字、句尾是 use an API key，
# N 比基準大、時間單位相同。「To increase your rate limit, log in and request an API key」「By using an API key you agree …」
# 「higher error rates when using an API key」「Higher rate limits come with an API key from …」句型都對不上。
# 另有整頁守門：頁面上任何一段寫到金鑰／認證／帳號／會員是必要的、匿名存取已關閉，或出現付費字樣，免註冊與金鑰提高速率都不採用。
_RATE_NUM=r'(?:\d[\d,]*(?:\.\d+)?|one|two|three|four|five|ten)'
_RATE_UNIT=r'requests?\s*per\s*(?:second|minute|hour|day)'
_W=r"(?:[\w'/-]+,?\s+)"
OPEN_API_KEY_RAISES_RATE=re.compile(r"\bincrease\s+"+_W+r"{0,4}?(?:rates?|limits?)\s+"+_W+r"{0,3}?to\s+("+_RATE_NUM+r"\s*(?:"+_RATE_UNIT+r"|RPS|RPM|RPD)),?"
    r"\s+"+_W+r"{0,6}?use\s+an\s+API\s+key\s*\.?\s*$",re.I)
_CREDENTIAL=re.compile(r"\b(?:keys?|tokens?|accounts?|credentials?|log(?:ged|ging)?[\s-]*ins?|sign(?:ed|ing)?[\s-]*(?:in|up)|regist\w+|authenticat\w+|members?(?:hip)?|subscri\w+)\b",re.I)
_TIER_WORDS=(r"\b(?:paid|paying|pay|pro|plus|business|enterprise|premium|(?<!non-)(?<!non)commercial|credit\s+card|payment|billing|billed|buy|purchas\w+|pricing|priced|plans?|tiers?|licen[cs]\w+|subscri\w+"
    r"|elevated|verified|verif\w+|upgrad\w+|contact|approv\w+|appl(?:y|ication)\w*|partners?|member\w*|customers?|sponsor\w*|donat\w+|fees?|institution\w*)\b")
_PAGE_PAID=r"\b(?:paid|paying|premium|enterprise|subscri\w+|upgrad\w+|purchas\w+|pricing|billing|billed|buy|(?:credit|payment)\s+card|(?:add|enter|provide)\s+a\s+card|payment\s+(?:method|details))\b"
_KEYISH=r"(?:API\s+keys?|keys?|tokens?|accounts?|credentials|authenticat\w+|authori[sz]ation|regist\w+|sign(?:ing)?\s+up|log(?:ging)?\s*in|membership)"
OPEN_API_PAGE_KEY_NEEDED=re.compile(
    r"\b(?:API\s+)?keys?\s+(?:(?:is|are)\s+)?(?:now\s+)?(?:required|mandatory|needed|necessary)"
    r"|\b(?:authentication|authori[sz]ation|registration|membership|(?:an?\s+)?(?:account|token|login|subscription))\s+(?:is\s+)?(?:now\s+)?(?:required|mandatory|needed|necessary)"
    r"|\b(?:requires?|needs?|must\s+have)\s+(?:an?\s+|your\s+|valid\s+){0,2}(?:\w+\s+)?(?:(?:api\s+)?key|token|account|authentication|registration|membership|login|credentials)\b"
    r"|\bmust\s+(?:[\w'-]+\s+){0,6}"+_KEYISH
    +r"|\bsign(?:ing)?\s+up\b[^.]{0,80}\b(?:API\s+key|token|credentials)"
    r"|\bto\s+(?:use|call|access|query)\s+(?:the|our|this)\s+(?:\w+\s+)?API\b[^.]{0,80}\b(?:API\s+key|accounts?|tokens?|credentials|sign\s+up|log\s*in)\b"
    r"|\b(?:create|generate|obtain|get|request)\s+(?:an?|your)\s+(?:API\s+key|token)\s+(?:to\s+(?:use|access|call|start|begin|make|authenticate)|before|first)\b"
    r"|\bwithout\s+(?:an?\s+)?(?:(?:API\s+)?key|token|account|regist\w+|authentication)\b,?[^.;]{0,60}?"+_REFUSED
    +r"|\b(?:restricted|limited|available|open)\s+(?:only\s+)?to\s+(?:\w+\s+){0,3}(?:members|subscribers|customers|partners|institutions|registered|authenticated|approved)\b"
    r"|\b(?:members|subscribers|customers|registered\s+users)[\s-]+only\b|\bunregistered\b[^.]{0,60}\b(?:not|never|cannot)\b"
    r"|\b(?:not|never|no\s+longer|cannot\s+be)\s+(?:accessible|available|permitted|allowed|possible|usable|used|accessed|called)\s+(?:\w+\s+){0,3}without\s+(?:regist\w+|an?\s+(?:API\s+)?key|authentication)"
    r"|\b(?:every|all|each)\s+(?:API\s+)?(?:requests?|calls?)\b[^.]{0,40}\b(?:API\s+key|token|authenticat\w+)|\b(?:API\s+key|token)\b[^.]{0,40}\b(?:every|all|each)\s+(?:API\s+)?(?:requests?|calls?)\b"
    r"|\b(?:each|every|per)\s+(?:API\s+)?key\b|\b(?:API\s+)?keys?\s+(?:is|are)\s+(?:rate[\s-]*)?limited\b|\b40[13]\b|\bunauthori[sz]ed\b"
    # 匿名存取已關閉／不服務匿名流量／沒帶金鑰的請求被擋／已登入才有。
    r"|\banonymous\s+(?:access|use|usage|traffic|requests?|calls?|clients?)\s+(?:\w+\s+){0,3}(?:turned\s+off|switched\s+off|disabled|removed|discontinued|retired|blocked|rejected)"
    r"|\b(?:not|never|no\s+longer|\w+n't)\s+(?:serve|accept|allow|support|permit)s?\s+anonymous\b"
    r"|\b(?:omit|omitting|lack|lacking|missing|without)\s+(?:(?:the|an?|any|your|valid)\s+)?(?:(?:API\s+)?keys?|credentials|tokens?)\b[^.;]{0,40}\b(?:turned\s+(?:away|down)|receive|return|get)\b"
    r"|\b(?:logged|signed)[\s-]+in\b"
    # 沒帶金鑰的請求被拒（requests that do not include an API key are rejected）；端點「expects the X-Api-Key header」。
    r"|\b(?:not|\w+n't)\s+(?:include|contain|carry|send|provide|supply|have)\s+(?:(?:the|an?|any|your|valid)\s+)?(?:(?:API\s+)?keys?|credentials|tokens?)\b[^.;]{0,60}?"+_REFUSED
    +r"|\bexpects?\s+(?:\w+\s+){0,4}(?:X-)?(?:API[\s-]*)?(?:keys?|tokens?|credentials)\b"
    r"|"+_PAGE_PAID,re.I)
# 肯定字樣只認英文：本庫的開放 API 文件頁都是英文，卡片欄位本來就是固定的中文樣板，不必翻譯；
# 中文的「免費方案／免費額度」加「請求／呼叫」在補助、課程、校園授權、獎項公告上到處都是，認了會誤標。
# 中文頁因此不會得到開放 API 宣稱（與改動前相同）；中文的否定字樣仍保留，只會擋、不會觸發。
# 「free use」要寫明是 API 的（free use of the API）：「Free use of the images is permitted」講的是圖片授權。
# 免費層 API 要同時寫到免費字樣與 API 用量字樣：「Free plan for individual users.」只講免費方案，不算；
# 只提到 rate limits 或 API keys（「API keys are issued to paying customers only」）也不算。
OPEN_API_FREE=re.compile(r'\bfree[\s-]*(?:allocation|access|plan|tier|use\s+of\s+(?:\w+\s+){0,2}APIs?\b|mode|model|to\s+start)|\bat\s+no\s+charge\b',re.I)
OPEN_API_USAGE=re.compile(r'\bAPIs?\b|developers?|\brequests?\b|\bcalls?\b|\btokens?\b|rate[\s-]*limit|\bquotas?\b|\bendpoints?\b|\bneurons?\b',re.I)
# 沒有免費層的寫法。否定只在同一個子句裡算數，所以這裡不必替每種「否定的是別的事」開例外：
# - 前置否定：「There is no free tier」「The API is not free」「not included in the free plan」「不提供免費方案」；
#   「No credit card needed for the free tier」否定的是信用卡，不算。
# - 後置否定：「free tier is no longer available」「free plan has been discontinued」「免費方案已停止」；
#   no longer 後面要接「不存在／不提供」這類字，「no longer limited to 5 requests」「no longer required to add a credit card」不算。
# - 免費方案不含 API：「free plan does not include API access」「免費方案不含 API 存取」；「does not include priority support」不算。
# - API 只給付費方案：「API access requires a paid plan」「API 須付費」；免費方案的請求被拒絕（超過額度的請求被拒絕不算）。
#   「does not require a paid account」「don't need a paid plan」是在說不必付費，不算。
# - 「Unlike a free trial, …」「like the free trial」是拿試用來對比，比對前先拿掉（NOT_A_TRIAL）。
# - 否定字只認 no／not／without／never／isn't／aren't／doesn't／don't：「We haven't changed the free tier limits」不是在否定免費層。
# ponytail: 仍是字樣比對，沒列到的否定寫法會漏；再擴充就改用結構化的方案比較表，不要繼續加片語。
_API_THING=r"(?:\w+\s+){0,2}(?:APIs?|access|requests?|calls?|tokens?|endpoints?)\b"
NEGATED_FREE=re.compile(r"\b(?:no|not|without|never|isn't|aren't|doesn't|don't)\s+(?!(?:\w+\s+){0,2}(?:credit\s+card|payment|charge|cost|fees?|required|needed|necessary)\b)(?:\w+\s+){0,3}free\b"
    r"|(?:不提供|無|沒有)免費|(?:未|不再?)提供\s*(?:free|免費)"
    r"|\bfree\s+(?:(?!not\b|never\b)\w+,?\s+){0,6}"+_GONE
    +r"|(?<!n't\s)(?<!not\s)(?<!never\s)\b(?:sunset(?:ted|ting)?|retir(?:ed|ing)|discontinu(?:ed|ing)|remov(?:ed|ing)|deprecat(?:ed|ing))\s+(?:\w+\s+){0,3}free\b"
    r"|\bfree\s+(?:\w+\s+){0,6}(?:(?:does\s+not|do\s+not|doesn't|don't|no\s+longer|cannot|can't)\s+(?:include|cover|have|get|offer|provide|allow|support|access|use|call)s?|excludes?)\s+"+_API_THING
    +r"|(?:免費|\bfree\s+\w+).{0,10}(?:停止|終止|取消|結束|下架)|(?:免費|\bfree\s+\w+).{0,10}(?:不含|不包括|不提供|無法使用)\s*(?:API|存取|請求|呼叫)"
    r"|\b(?:(?<!n't\s)(?<!not\s)(?<!never\s)(?:requires?|needs?)|only\s+(?:on|for|with|to|available\s+(?:on|to|for|with)))\s+(?:\w+\s+){0,3}(?:paid|paying|subscription|premium|enterprise)\b|\b(?:paid|paying|premium|enterprise)\s+(?:\w+\s+){0,3}only\b|\bonly\s+(?:\w+\s+){0,2}(?:paid|paying|premium|enterprise)\b"
    r"|[須需]付費|付費(?:方案|用戶|會員)?(?:才|限定|專屬)"
    r"|\bfree\s+(?:\w+\s+){1,3}(?:requests?|calls?|access)\s+(?:(?!not\b|never\b)\w+\s+){0,3}(?:rejected|denied|refused|blocked)\b|(?:免費|\bfree\s+\w+)[^，,;；]{0,16}(?:請求|存取)[^，,;；]{0,6}(?:拒絕|失敗)",re.I)
# 限期試用不是免費層：試用字樣當成斷點，免費字樣與 API 用量字樣要在試用字樣的同一側才算。
FREE_TRIAL=re.compile(r'\bfree\s+trial\b|免費試用',re.I)
NOT_A_TRIAL=re.compile(r"\b(?:unlike|like|as\s+with|not|rather\s+than|instead\s+of|\w+n't)\s+(?:an?\s+|the\s+|our\s+)?(?:\w+\s+)?free\s+trial\b|(?:不是|並非|不同於|有別於)\s*(?:限期)?(?:免費試用|free\s+trial)",re.I)
# 頁面要看得出是供應商自己的 API 條款（速率限制、計量額度、金鑰規定、公開 API 文件）才適用開放 API 規則；
# 只出現「API endpoints」一詞（課程說學員可用 API endpoints 做專題）不算。
# 研究額度申請頁、補助與課程公告只出現 free 或 API 一詞不算。
OPEN_API_DOC=re.compile(r"\bAPI\s+(?:reference|documentation|docs|calls?)\b|\b(?:REST|public)\s+APIs?\b|publicly\s+(?:accessible|available)\s.{0,20}APIs?\b"
    r"|rate[\s-]*limit|\b\d[\d,.]*\s*(?:API\s+)?(?:Neurons?|tokens?|requests?|calls?)\s*(?:(?:per|/)\s*(?:second|minute|hour|day|month)|monthly|daily)|\b(?:RPS|RPM|RPD|TPM|TPD)\b"
    r"|polite\s+pool|no\s+(?:api\s+)?key\s+(?:is\s+)?required|\bkeys?\s+(?:is|are)\s+required|requires?\s+an?\s+(?:api\s+)?key|without\s+authentication|authentication\s+is\s+not\s+required",re.I)
# 標題寫明學生／教師／教育的是學生優惠；只有 Academic 的標題（Academic Graph API）不算。
STUDENT_TITLE=re.compile(r'學生|教師|教育|students?|educat|campus',re.I)
# 「not limited to students」是在說不限學生，不是學生優惠；找對象前先拿掉。比對去空白後的文字。
NOT_STUDENT_ONLY=re.compile(r"(?:not|n't)(?:limited|restricted|exclusive|only|just)*(?:to|for)?(?:students?|educators?|teachers?)",re.I)
# 句界：句末標點後面要接空白再接大寫／中日韓字／引號括號或文末才切，所以「1.5 requests」「v3.0」、網址不會被切開；
# 「i.e.」「e.g.」「approx.」「etc.」「vs.」與單一大寫字母縮寫（「U.S. Geological Survey」）後面不切。
SENTENCE_END=re.compile(r'(?<=[.!?])(?<!\b[iI]\.e\.)(?<!\b[eE]\.g\.)(?<!\b[aA]pprox\.)(?<!\betc\.)(?<!\bvs\.)(?<!\b[A-Z]\.)\s+(?=[A-Z\u3400-\u9fff"“‘\'(\[]|$)|[。．！？\n]')
# 子句界：轉折與並列。否定只抵銷同一個子句裡的肯定：
# 「No key required for search, but an API key is required for bulk downloads.」前半仍成立。
# 「, and」也是子句界：「The free plan gives you 100 requests per day, and batch endpoints are only available on paid plans.」前半仍成立。
CLAUSE_END=re.compile(r',?\s*\b(?:but|although|though|however|whereas|while)\b,?|,\s*and\b|[;；，]|但是?|不過|惟|然而',re.I)
PARENTHETICAL=re.compile(r'\([^()]*\)|（[^（）]*）')


def unit_sentences(units):
    return [s for s in SENTENCE_END.split(' '.join(u['text'] for u in units)) if s.strip()]


def clause_claims(units,positive,guard,also=None):
    """有沒有一個子句寫到 positive 而且同一個子句沒有 guard；有 also 時，also 要出現在 positive 後面
    （「free tier with 100 API calls」算，「API calls must upgrade from the free plan」不算）。
    整句完全沒有 guard 時，positive 與 also 可以分散在同一句的不同子句。括號裡的補充不擋住括號外的否定。"""
    def guarded(text):return guard and (guard.search(text) or guard.search(PARENTHETICAL.sub(' ',text)))
    for sentence in unit_sentences(units):
        for piece in FREE_TRIAL.split(NOT_A_TRIAL.sub(' ',sentence)):
            for part in (CLAUSE_END.split(piece) if guarded(piece) else [piece]):
                if part and not guarded(part) and any(not also or also.search(part,m.end()) for m in positive.finditer(part)):return True
    return False


# 「No registration is needed」「does not require an API key」是在說不必，整頁守門前先拿掉。
_NOT_NEEDED=re.compile(r"\bno\s+(?:API\s+)?(?:keys?|registration|authentication|account|token|login)\s+(?:is\s+|are\s+)?(?:required|needed|necessary)"
    r"|\b(?:not|never|no\s+longer|\w+n't)\s+(?:require|need)s?\s+(?:an?\s+|any\s+)?(?:API\s+)?(?:keys?|registration|authentication|account|token|login)\b",re.I)


def page_sentences(blocks):
    return [s for b in blocks or () for s in SENTENCE_END.split(b['text']) if s.strip()]


def _rate_value(rate):
    """「3 requests per second」「10 rps」→ (3.0, 's')；讀不出來回 None。"""
    m=re.match(r'\s*('+_RATE_NUM+r')\s*(?:URL\s*)?(?:requests?\s*per\s*([smhd])|RP([SMD]))',rate,re.I)
    if not m:return None
    word={'one':1,'two':2,'three':3,'four':4,'five':5,'ten':10}.get(m.group(1).lower())
    return (float(word if word else m.group(1).replace(',','')),(m.group(2) or m.group(3)).lower())


def sentence_rates(sentence):
    """(速率字樣, 所在子句)。數字後置的那種在否定句裡不算（「We no longer limit requests per second to 3」）。"""
    for part in CLAUSE_END.split(sentence):
        for m in API_RATE.finditer(part or ''):
            if m.group(1):yield m.group(1),part
            elif not _NEG.search(part[:m.start(3)]):yield f'{m.group(3)} {m.group(2)}',part


def key_raises_rate(units):
    """同一區塊：先有一句不提金鑰的速率（基準），後面一句寫帶金鑰提高到更大的數字。"""
    baselines=[]
    for sentence in unit_sentences(units):
        m=OPEN_API_KEY_RAISES_RATE.search(sentence)
        if m and not _NEG.search(sentence):
            raised=_rate_value(m.group(1))
            if raised and any(b[1]==raised[1] and b[0]<raised[0] for b in baselines):return True
        elif not _CREDENTIAL.search(sentence) and not _NEG.search(sentence):
            baselines+=[v for v in (_rate_value(rate) for rate,_ in sentence_rates(sentence)) if v]
    return False


def no_key_claim(units,blocks=None):
    """blocks 是整頁的區塊：免註冊與「金鑰只提高速率」兩種宣稱要整頁都沒有金鑰必要／付費字樣才成立。"""
    if clause_claims(units,OPEN_API_NO_KEY,None) or clause_claims(units,OPEN_API_NO_AUTH,OPEN_API_KEY_REQUIRED):return True
    raw=' '.join(u['text'] for u in units)
    # 整頁任何一段有中日韓文字就不啟用（中文頁可能用中文寫金鑰必要，英文守門看不到）。
    if any(_CJK.search(b['text']) for b in (blocks or units)):return False
    no_reg=OPEN_API_NO_REG.fullmatch(raw)
    if not (no_reg and not (_NOTE_BAD.search(no_reg.group(1) or '') or _NEG.search(no_reg.group(1) or ''))) and not key_raises_rate(units):return False
    page=page_sentences(blocks if blocks is not None else units)
    return not any(OPEN_API_PAGE_KEY_NEEDED.search(_NOT_NEEDED.sub(' ',s)) or OPEN_API_KEY_REQUIRED.search(s) for s in page)


def polite_pool_claim(units):
    return clause_claims(units,OPEN_API_POLITE,OPEN_API_POOL_GONE)


def free_tier_claim(units):
    return clause_claims(units,OPEN_API_FREE,NEGATED_FREE,OPEN_API_USAGE)


def open_api_page(blocks):
    """開放 API 規則認得的頁面才回傳資格句。標題（第一個標題區塊）寫明學生優惠的頁面，正文提到 free plan、API keys 也不算；
    看不出是公開 API 文件的頁面（研究額度、補助公告）也不算。"""
    title=next((b['text'] for b in blocks if b.get('kind')=='heading'),'')
    if STUDENT_TITLE.search(title) or not OPEN_API_DOC.search(' '.join(b['text'] for b in blocks)):return None
    return open_api_clause(blocks)


def open_api_clause(blocks):
    """開放研究／免費層 API 資格：僅認公開正文裡明確寫到免金鑰、禮貌池、開放存取或免費層／速率規範的段落。"""
    for clause,units in safe_units(blocks):
        if units[0].get('kind')=='heading':continue
        if no_key_claim(units,blocks) or polite_pool_claim(units):
            return {'text':'公開開放之研究／書目 API（基本查詢免金鑰或採禮貌池，免限學生身分）；實際速率、授權與註冊條件請核對來源',
                    'degrees':[],'units':units,'kind':'eligibility_clause'}
    for clause,units in safe_units(blocks):
        if units[0].get('kind')=='heading':continue
        if free_tier_claim(units):
            return {'text':'公開開放之免費層／開發者 API（免限學生身分，多須註冊取得 API Key）；僅限處理公開資料，實際額度與條款請核對來源',
                    'degrees':[],'units':units,'kind':'eligibility_clause'}
    for clause,units in safe_units(blocks):
        if units[0].get('kind')=='heading':continue
        if OPEN_API_PUBLIC.search(clause):
            return {'text':'公開之研究／書目 API（免限學生身分）；金鑰、速率與條款請核對來源',
                    'degrees':[],'units':units,'kind':'eligibility_clause'}
    return None


# 數字寫在後面的只認一種句型：「… limits (the number of) requests per second (rps) to 3」，數字後面就是子句結尾。
# 「grew requests per day to 5 million」「restrict requests per minute to 100 during incidents」「the limit on requests per second to 3 of our mirrors」不算。
RATE_PRE=re.compile(r'(?<![\d.,])('+_RATE_NUM+r'\s*(?:URL\s*)?(?:'+_RATE_UNIT+r'|RPS|RPM|RPD))\b',re.I)
API_RATE=re.compile(RATE_PRE.pattern
    +r'|\blimits?\s+(?:the\s+number\s+of\s+)?('+_RATE_UNIT+r')(?:\s*\([^()]{0,12}\))?\s+to\s+('+_RATE_NUM+r')\b(?=\s*[.!]?\s*$)',re.I)
# 第二個速率只在它自己的子句寫到 API key 時才列（匿名與帶金鑰兩個數字）；子句講的是別的對象（方案、會員、贊助者、機構、合約）就不列。
RATE_WITH_KEY=re.compile(r'\bAPI\s+keys?\b',re.I)
RATE_AUDIENCE=re.compile(_TIER_WORDS+r"|\b(?:accounts?|backers?|organi[sz]ations?|supporters?|contracts?|gold|silver|platinum|teams?|staff)\b",re.I)


def discover_api_quota(blocks):
    """僅用於 research_tools 開放 API：從原文正文萃取具原文佐證的免費額度／速率摘要，不編造未載數字。"""
    parts=[];used_units=[];seen_locs=set()
    def add(summary,units):
        if summary in parts or len(parts)>=2:return
        parts.append(summary)
        for u in units:
            if u['locator'] not in seen_locs:
                seen_locs.add(u['locator']);used_units.append(u)
    for _,units in safe_units(blocks):
        if units[0].get('kind')=='heading':continue
        raw=' '.join(u['text'] for u in units)
        neurons=re.search(r'(\d[\d,]*)\s*Neurons?\s*(?:per\s*day|/day)',raw,re.I)
        if neurons:
            add(f'免費額度：每日 {neurons.group(1)} Neurons（詳見來源）',units)
        # 數字要整個取：「1.5 requests per second」不能只取到 5。
        # 數字寫在後面的（「limits requests per second (rps) to 3」）也認；同一段最多列兩個速率（匿名與帶金鑰）。
        first=RATE_PRE.search(raw);rates=[]
        if not _CJK.search(raw):
            for sentence in unit_sentences(units):
                for rate,part in sentence_rates(sentence):
                    if rate not in rates and (not rates or (RATE_WITH_KEY.search(part) and not RATE_AUDIENCE.search(part) and not _NEG.search(part))):
                        rates.append(rate)
        if first and not rates:rates=[first.group(1)]
        if rates:
            add(f'速率限制提及 {"、".join(rates[:2])}（詳見來源原文與各端點條件）',units)
    for _,units in safe_units(blocks):
        if len(parts)>=2:break
        if units[0].get('kind')=='heading':continue
        raw=' '.join(u['text'] for u in units)
        if no_key_claim(units,blocks):
            add('免金鑰即可進行基本公開查詢（詳見來源）',units)
        elif polite_pool_claim(units):
            add('公開免費存取，請求附 email 可進入 Polite Pool 提升速率（詳見來源）',units)
        elif free_tier_claim(units):
            add('提供免費層／免費存取方案（實際額度與限制以來源頁為準）',units)
        elif re.search(r'rate\s*limit(?:s|ing)?|\b(?:RPM|RPD|TPM|TPD)\b',raw,re.I):
            add('受速率限制規範（RPM／RPD／TPM 等額度詳見來源）',units)
    if not parts:return None
    return {'text':'；'.join(parts),'units':used_units}


def audience_clause(blocks,category):
    """找不到學位資格時，依來源類別找申請對象的句子；只標出有這段，細節讓讀者看來源。"""
    norm_cat='ai' if category=='research_tools' else category
    audience,rule,text={'living':(LIVING_AUDIENCE,LIVING_RULE,'申請對象請核對來源'),
                        'ai':(PERK_AUDIENCE,PERK_RULE,'學生優惠；適用對象與驗證方式請看來源')}.get(norm_cat,(None,None,None))
    if not audience:return None
    for clause,units in safe_units(blocks):
        if units[0].get('kind')=='heading':continue
        if audience.search(NOT_STUDENT_ONLY.sub('',clause) if norm_cat=='ai' else clause) and rule.search(clause):
            return {'text':text,'degrees':degree_terms(clause),'units':units,'kind':'eligibility_clause'}
    # 資格常寫在「四、申請資格」這種小標題底下，段落本身不再重複「申請資格」：取小標題後第一段寫到身分的。
    for i,block in enumerate(blocks):
        if block.get('kind')=='heading' and rule.search(compact(block['text'])):
            for other in blocks[i+1:i+4]:
                if other.get('kind')=='heading':break
                if audience.search(compact(other['text'])) and not (INJECTION.search(other['text']) or PRIVATE.search(other['text'])):
                    return {'text':text,'degrees':degree_terms(compact(other['text'])),'units':[other],'kind':'eligibility_clause'}
    # 學生優惠的產品頁常把資格放在動態載入的區塊；標題寫明對象（例如「for Students」）就以標題為據，細節讓讀者看來源。
    # 公開研究 API 正文有免金鑰／公開存取句時優先認成開放 API，避免「Academic Graph API」因標題含 Academic 被誤標為學生優惠。
    if norm_cat=='ai':
        found=open_api_page(blocks)
        if found:return found
        for clause,units in safe_units(blocks):
            if units[0].get('kind')=='heading' and PERK_TITLE.search(clause):
                return {'text':text,'degrees':degree_terms(clause),'units':units,'kind':'eligibility_clause'}
    return None


# 給研究人員的 AI 方案（例如「Claude Team plan for scientists」）資格寫的是計畫主持人或研究機構人員，不是學生。
# 頁面上的使用者見證常寫「PhD student」，不能當成申請資格；所以 ai 類別先找寫明研究人員資格的句子。
RESEARCHER_AUDIENCE=re.compile(r'principalinvestigators?|\(PIs?\)|faculty|researchers?|scientists?|研究人員|研究者|計畫主持人',re.I)
RESEARCHER_RULE=re.compile(r'eligib|qualif|申請資格|可申請|得申請',re.I)


def researcher_clause(blocks):
    for clause,units in safe_units(blocks):
        if units[0].get('kind')=='heading' or PERK_AUDIENCE.search(clause):continue
        if RESEARCHER_AUDIENCE.search(clause) and RESEARCHER_RULE.search(clause):
            pi=re.search(r'principalinvestigator|\(PIs?\)|計畫主持人',clause,re.I)
            # 同一句寫到主持人再把研究團隊加進來時，一併說明團隊成員不是自己申請。
            team='；研究團隊成員由主持人加入使用' if pi and re.search(r'team|團隊',clause,re.I) else ''
            found={'text':('由計畫主持人（PI）或同等職位申請' if pi else '研究人員')+team+'；適用對象與驗證方式請看來源',
                   'degrees':[],'units':units,'kind':'eligibility_clause'}
            if pi:found['applicant']='principal_investigator'
            return found
    return None


# 只認「在學或畢業三年內之學生」「在學學生或畢業未滿一年者」這種申請人身分的並列；
# 「畢業後三年內需返院服務」「須於畢業一年內發表」是義務，「畢業三年內曾獲本獎者不得再申請」是排除，都不算。
ALUMNI=re.compile(r'(?:在學|學生)(?:或|及|、)(?:已)?(畢業(?:未滿)?[一二三四五六七八九十兩\d]+(?:個月|年)(?:內|以內)?)(?:之|的)?(?:學生|研究生|者|校友)')


def discover_identity(blocks,category=None):
    if category in ('ai','research_tools'):
        found=researcher_clause(blocks)
        if found:return found
    options=[]
    for text,units in safe_units(blocks):
        if units[0].get('kind')=='heading':continue
        # A student's transcript or a salary table is not an enrollment criterion.
        if re.search(r'成績單|學位證書|每月|每年.{0,8}元|支給|薪資|給付|上限|下限',text):continue
        student=bool(re.search(r'(?:PhD|doctoral|graduate|undergraduate|college)s?tudents?|undergraduates?|students?.{0,40}(?:enrolled|pursuing)|eligible.{0,12}students?|'
            r'(?:學士班|大學部|醫學系).{0,8}學生|醫學生|'
            r'(?:公私立)?大學[一二三四]年級|(?:公私立)?大學(?:校院|院校).{0,10}學生|'
            r'(?:高中|高職|高級中等|國中|國小|大專校院).{0,10}(?:學生|在學)|'
            r'在學.{0,16}(?:學生|研究生)|(?:本[校院系所]|國內).{0,12}研究生|(?:現正|現)?就讀.{0,36}(?:博士|碩士|研究所|大專|大學|高中|高職|五專|國中|國小|小學|幼兒園)|'
            r'(?:博士班|碩士班|碩[、及或與]?博(?:士)?班|博[、及或與]?碩(?:士)?班).{0,10}(?:學生|研究生)|研究生[：:].{0,30}(?:博士|碩士)',text,re.I))
        if not student:continue
        if re.search(r'鼓勵|吸引|發揮潛能|目的',text) and not re.search(r'申請資格|凡|應具|須具|現正就讀',text):continue
        positive=[part for part in re.split(r'[，,；;。]',text)
            # 「本校全體學生（碩專班、博士班學生除外）」：被排除的學制不能算成申請對象。
            if not re.search(r'不得|不含|不包括|排除|不適用|除外|不開放|不受理',part)]
        degrees=degree_terms('；'.join(positive))
        parts=[_degree_summary(degrees)]
        # 「限本院在學或畢業三年內之學生」：校友也能申請，只寫「在學學生」會把資格說窄。
        alumni=next((m for sentence in re.split(r'[。；;]',text) if not re.search(r'不得|不可|不適用',sentence)
                     for m in [ALUMNI.search(sentence)] if m),None)
        if alumni:parts[0]=('在學或'+alumni.group(1)+'學生') if parts[0]=='在學學生' else parts[0]+'（含'+alumni.group(1)+'者）'
        if '本院' in text:parts.append('本院所屬範圍')
        elif '本校' in text:parts.append('本校學籍範圍')
        elif re.search(r'國內.{0,12}大學',text):parts.append('國內大學學籍範圍')
        if '在學一年以上' in text:parts.append('在學須滿一年')
        if '系所推薦' in text:parts.append('須經系所推薦')
        if re.search(r'不含|不得|排除|非在職|除外|不開放|不受理',text):parts.append('另有排除條件')
        parts.append('其餘資格、排除與文件要求請核對來源')
        score=3*bool(re.search(r'資格|凡|現正就讀|應具|須具|eligib',text,re.I))+bool(degrees)
        options.append((score,{'text':'；'.join(parts),'degrees':degrees,'units':units,'kind':'eligibility_clause'}))
    if options:return max(options,key=lambda item:item[0])[1]
    found=audience_clause(blocks,category)
    if found:return found
    # Useful descriptors do not become strict degree/candidate filter matches.
    for text,units in safe_units(blocks):
        if '博士候選人' in text and re.search(r'培育|獎勵|計畫|博士論文',text):
            fields=[name for name in ('人文','社會科學') if name in text]
            return {'text':'博士候選人相關計畫'+('（'+ '／'.join(fields)+'領域）' if fields else '')+'；完整資格請查要點與各所公告',
                    'degrees':[],'units':units,'kind':'program_descriptor'}
        if '教學助理' in text and re.search(r'制度|辦法|申請',text):
            return {'text':'教學助理相關制度；實際任用身分與資格請查辦法及個別招募',
                    'degrees':[],'units':units,'kind':'program_descriptor'}
        if '研究生獎勵金' in text and re.search(r'制度|辦法|申請|實施',text):
            return {'text':'研究生獎勵金相關制度；獎助與勞僱分流及各系所資格請查原文',
                    'degrees':[],'units':units,'kind':'program_descriptor'}
    return None


def discover_organizations(blocks):
    roles={'receiver':[],'funder':[],'announcer':[]}
    # Role-bearing expressions; never collect every organization mentioned.
    target=r'(?:所屬(?:院系所|系所|學院|學系)|各(?:研究所|系所|學院|單位)|申請機構|本(?:會|院|校|局|中心)|[\u4e00-\u9fff]{2,16}(?:委員會|研究院|大學|基金會|學院|處|中心|組|局))'
    patterns={
        'receiver':[r'(?:送交|送至|送達|向|洽)(?P<name>'+target+r')(?:提出|申請|辦理|彙|各|[（(，,。；;：:]|$)',
                    r'(?:收件單位|受理單位|承辦單位)[：:](?P<name>'+target+r')'],
        'funder':[r'(?:經費由|經費來源[：:]|補助單位[：:])(?P<name>'+target+r')',
                  r'(?P<name>'+target+r')(?:補助|提供經費|編列預算)'],
        'announcer':[r'(?:主辦單位|公告單位)[：:](?P<name>'+target+r')']}
    for text,units in safe_units(blocks):
        if units[0].get('kind')=='heading':continue
        for role,expressions in patterns.items():
            for expression in expressions:
                for match in re.finditer(expression,text):
                    name=re.sub(r'^(?:獲|由|經|請|並|得|可|予以)+','',match['name'])
                    if re.search(r'不(?:向|由|送)|無須|不得',text[max(0,match.start()-4):match.end()]):continue
                    if name not in [claim['value'] for claim in roles[role]]:
                        roles[role].append({'value':name,'units':units})
    return {role:claims for role,claims in roles.items() if claims}


def recurring_time(text):
    """Preserve a recurring rule, never assign the current year."""
    if not re.search(r'申請|受理|截止|彙送|送件',text) or not re.search(r'每年|每學期|各所.*截止|截止.*洽',text):return None
    if re.search(r'核定|出國|購買|訂閱|結果|發放|報到',text):return None
    months=re.findall(r'([一二三四五六七八九十\d]{1,3})月([一二三四五六七八九十廿卅\d]{1,3})日',text)
    if not months:return None
    actor='institution' if re.search(r'申請機構|學校彙|備函',text) else 'college' if '學院彙' in text else 'student' if re.search(r'學生|申請人|申請者',text) else 'unit'
    rule='；'.join(month+'月'+day+'日' for month,day in months)
    return {'actor':actor,'action':'依常態規則辦理；當期年度與收件窗口另查',
            'deadline':{'kind':'relative','value':None,'timezone':'Asia/Taipei',
                        'note':'來源常態月日：'+rule+'；不換算為當期日期，起訖與程序依原文確認'}}


def time_actor(text):
    if re.search(r'申請機構|學校彙|備函',text):return 'institution'
    if re.search(r'各學院|學院彙',text):return 'college'
    if re.search(r'學生|同學|研究生|青年|申請人|申請者',text):return 'student'
    return 'unit'


def is_student_document(blocks):
    """文件對象是學生本人：沒寫主詞的「申請期間」才算學生的期間，不算學校或單位的。"""
    safe=[b['text'] for b in blocks if not INJECTION.search(b['text'])]
    identity=discover_identity(blocks)
    if identity and identity['kind']=='eligibility_clause' and identity['degrees']:
        return True
    # 「(一)申請對象」常自成一段、條件在下一段，所以相鄰兩段接起來看。
    joined=[a+b for a,b in zip(safe,safe[1:]+[''])]
    return (any(re.search(r'學校電子郵件投件申請|線上報名表單|即日起開放報名|報名對象[：:]|申請資格[：:].{0,30}(?:學生|博士生|碩士生)|申請對象[：:]?.{0,40}(?:學生|博士生|碩士生)',text) for text in joined)
            and not any(re.search(r'學校彙|學院彙|系所彙整',b['text']) for b in blocks))


_EN_MONTH_RE = (
    r'(?:january|jan|february|feb|march|mar|april|apr|may|june|jun|'
    r'july|jul|august|aug|september|sept|sep|october|oct|november|nov|december|dec)\.?'
)
_EN_DAY_RE = r'\d{1,2}(?:st|nd|rd|th)?'
_EN_CONN_RE = r'\s*(?:to|through|until|[-~–—])\s*'
_EN_EXPLICIT_DATE_RE = (
    r'20\d{2}[/-]\d{1,2}[/-]\d{1,2}'
    r'|' + _EN_MONTH_RE + r'\s*' + _EN_DAY_RE + r'(?:\s*,?\s*20\d{2})?(?:' + _EN_CONN_RE + r'(?:' + _EN_MONTH_RE + r'\s*)?' + _EN_DAY_RE + r')?\s*,?\s*20\d{2}'
    r'|' + _EN_DAY_RE + r'\s*' + _EN_MONTH_RE + r'(?:\s*,?\s*20\d{2})?(?:' + _EN_CONN_RE + _EN_DAY_RE + r'\s*' + _EN_MONTH_RE + r')?\s*,?\s*20\d{2}'
    r'|' + _EN_DAY_RE + _EN_CONN_RE + _EN_DAY_RE + r'\s*' + _EN_MONTH_RE + r'\s*,?\s*20\d{2}'
)
_EN_LABEL_RE = (
    r'(?:application|submission|nomination|registration)?\s*deadline'
    r'|applications?\s*(?:close|due)'
    r'|apply\s*by'
    r'|due\s*date'
    r'|closing\s*date'
    r'|submission\s*window'
    r'|open\s*(?:from|until|through)'
)
_EN_TAIL_RE = re.compile(
    r'^[:：\s]*(?:(?:on|by|is|for|from|until|through|before)[:：\s]*){0,2}(?P<date>(?:' + _EN_EXPLICIT_DATE_RE + r')(?!\d))',
    re.I,
)


def labelled_date_clause(clause):
    """Parse a date adjacent to the application label, never the first page date."""
    year=r'(?:20\d{2}|1\d{2})[年/.\-]|[一二三四五六七八九〇零]{3}年'
    prefix=r'^[：:自從為截至即日起公告日\s]*(?:民國)?(?:'+year+r')'
    for pattern in (r'申請期間|申請時間|申請時程|申請日期|受理期間|收件期間|收件日期|報名期間|報名時間',
                    r'(?:申請|報名|收件|受理)?截止(?:日期?|時間)?(?:為|至)?|(?:申請|兌換|報名|收件|受理)期限(?:為)?|(?:最遲)?應於|請於|申請至|收件至|報名至|從即日起至|自即日起至|自公告日起至'):
        for label in reversed(list(re.finditer(pattern,clause))):
            tail=clause[label.end():]
            if re.match(prefix,tail):
                return tail
    m_pre=re.search(r'(自(?:民國)?(?:'+year+r')[^。；;\n]{4,40}止)(?:受理(?:線上)?申請|開放(?:線上)?申請)',clause)
    if m_pre:
        return m_pre.group(1)
    for label in reversed(list(re.finditer(_EN_LABEL_RE,clause,re.I))):
        tail=clause[label.end():]
        m_en=_EN_TAIL_RE.match(tail)
        if m_en:
            return tail[m_en.start('date'):]
    return None
