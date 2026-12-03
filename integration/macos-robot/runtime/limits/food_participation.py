"""Local food signals only. No model calls or unbounded topic continuation."""
import re
import unicodedata

FOOD_TOPIC='中国大陆各地美食'
EXCLUSIONS=re.compile(
    r'\bfood\s+for\s+thought\b|\b(?:bus|train|air|taxi|ticket)\s+fares?\b'
    r'|\b(?:code|alphabet|tag|primordial)\s+soup\b|心灵鸡汤|精神鸡汤|毒鸡汤|汤姆(?:森|逊)?',re.I)
BASIC=re.compile(
    r'\b(?:foods?|soups?|broths?|fare|meals?|dishes?|cuisine|restaurants?|eateries|cafeteria)\b'
    r'|汤|食物|饭菜|菜肴|餐食|餐馆|餐厅|饭店|面条|米饭|吃的',re.I)
CUES=re.compile(
    r'\b(?:canto|cantonese|northern|southern|chinese|sichuan|szechuan|hunan|guangdong|shanghai|'
    r'crave|craves|craving|like|likes|love|loves|loving|enjoy|enjoys|enjoying|prefer|favorite|favourite|'
    r'eat|eats|eating|ate|eaten|drink|drinking|sip|sipping|order|ordered|'
    r'cooked|cooking|chef|menu|hungry|hunger|delicious|tasty|taste|tastes|flavou?r|flavou?rs|'
    r'good|g+o{2,}d+|great|amazing|awesome|fantastic|excellent|nice|bad|terrible|bland|yummy|'
    r'flavou?rful|appeti[sz]ing|mouthwatering|overcooked|undercooked|texture|'
    r'spicy|sour|salty|sweet|bitter|umami|aromatic|fresh|juicy|tender|chewy|crispy|'
    r'hot|cold|boiled|boiling|steamed|steaming|braised|braising|fried|frying|roasted|roasting|'
    r'simmer|simmered|stewed|chicken|pork|beef|lamb|duck|fish|seafood|mushroom|tofu|ginger|pepper|'
    r'queue|queuing|queueing|waiting)\b'
    r'|北方|南方|广东|四川|湖南|云南|贵州|粤式|川味|喝|炖|煲|煮|蒸|炒|烧|烤|炸|吃|'
    r'鲜|香|辣|酸|咸|甜|苦|烫|凉|冷|热|鸡|鸭|鱼|肉|排骨|猪肚|牛肉|羊肉|食材|调味|排队|等位',re.I)
EXIT=re.compile(
    r'不聊(?:吃的|美食|菜|食物)|别聊(?:吃的|美食)|换个话题|说点别的|另一个话题'
    r'|\b(?:changing the subject|another topic|on another note|off[ -]topic|moving on|stop talking about food)\b',re.I)
NOT_CONTINUATION=re.compile(
    r'\b(?:good (?:morning|evening|night|point|job|news|luck)|code|software|deploy(?:ment)?|build|download|'
    r'bus|train|flight|taxi|ticket|server|network|reply|response)\b|早上好|晚上好|晚安|代码|服务器|公交|火车|航班|车票',re.I)
CONTINUATION=re.compile(
    r'\b(?:waiting|queuing|queueing|queue|worth the wait|worth waiting|worth it|looks delicious|'
    r'looks tasty|looks good|sounds delicious|sounds tasty|tastes (?:good|delicious|amazing|great)|so+ good|'
    r'(?:it|this|that) (?:must|should|might|could) be good|people (?:are )?(?:waiting|queuing)|'
    r'how much|where is (?:it|that|this)|where exactly|which place)\b'
    r'|排队|等位|值得等|好吃|好喝|看着不错|看起来不错|看起来好吃|人好多|人不少|人很多|这么多人|'
    r'多少钱|哪家|这家店|那家店|地址在哪|在哪儿|在哪里',re.I)


def authored_text(text):
    """Exclude pasted/code/quote material and nicknames from food evidence."""
    text=unicodedata.normalize('NFKC',str(text))
    text=re.sub(r'https?://\S+','',text,flags=re.I)
    text=re.sub(r'```.*?(?:```|$)','',text,flags=re.S)
    lines=[]
    for line in text.splitlines():
        if re.match(r'^\s*引用\s+.+?\s*的消息\s*[:：]',line):break
        if line.lstrip().startswith('>'):continue
        lines.append(line)
    text='\n'.join(lines).strip()
    if re.fullmatch(r'[“\"「].*[”\"」]',text,flags=re.S):return ''
    text=re.sub(r'@[^\s,，:：]+\s*','',text)
    return EXCLUSIONS.sub(' ',text).strip()


def combination(text):
    return bool(BASIC.search(text) and CUES.search(text))


def continuation(text):
    return bool(text and not NOT_CONTINUATION.search(text) and
                (CONTINUATION.search(text) or BASIC.search(text)))


def rules_for(config,chat_id):
    return config.get('group_food_rules',{}).get(str(chat_id))


def validate_rules(config):
    groups=config.get('group_food_rules',{})
    if not isinstance(groups,dict) or len(groups)>10:raise ValueError('invalid_food_rules')
    for chat,rule in groups.items():
        topics=config.get('group_priority_topics',{}).get(chat,[])
        if (not isinstance(rule,dict) or rule.get('topic')!=FOOD_TOPIC
                or not any(t.get('name')==FOOD_TOPIC for t in topics)
                or type(rule.get('context_seconds')) is not int or not 1<=rule['context_seconds']<=180
                or type(rule.get('max_intervening_messages')) is not int or not 1<=rule['max_intervening_messages']<=3
                or type(rule.get('anchor_chars')) is not int or not 1<=rule['anchor_chars']<=400):
            raise ValueError('invalid_food_rules')
