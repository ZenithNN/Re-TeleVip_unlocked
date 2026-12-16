#!/usr/bin/env python3
"""
Re:TeleVip 解锁补丁生成器 v2 —— 字符串锚点定位版（抗 R8 版本漂移）
================================================================

与 v1（按类名硬编码 hf/i5/k5…）不同，本版**按字符串锚点自动定位类**，再按方法
签名取补丁点。R8 full mode 每版会重排类名（a..z / a0..），但字符串字面量不会被
混淆，因此以锚点定位类可以跨 1.6.12 / 1.7 / 1.7.1 / 未来版本复用，无需每版手工
重找类名。

锚点（字符串字面量，均已在 1.7.1 复核唯一或结构性唯一）：

  - 凭证类   cred_class   : 含 "re-televip-account"
  - 高级版子系统 premium   : 含 "PremiumPass" 且含返回凭证类的方法 i()L<cred>;
  - 盗版判决 judge_class   : 含 "CloneKillVerdict"
  - 通知弹窗 notify_class  : 含 "n0t1ce"
  - 构建身份 identity      : 含 "build identity"
  - 设置注册 settings      : 同时含 CloudBackup/DailyCloudBackup/LiveAdListRefresh/PremiumSettings

补丁点（方法签名，跨版稳定）：

  1) premium.d()Z                 -> return true   (高级版子系统可用)
  2) premium.q()Z                 -> return true   (已订阅)
  3) premium.i()L<cred>;          -> 伪证(2100 到期 / 账号不限)
  4) judge.a()Z                   -> return false  (判决查询)
  5) judge.b()Z                   -> return false  (判决入口带弹窗)
  6) judge.c(Ljava/lang/String;)Z -> return false  (接收/落盘判决)
  7) notify.d()V                  -> return-void   (通知弹窗本体)
  8) identity.d()Ljava/lang/String; -> 官方证书 SHA-256 常量 (骗过 CloneKill)

可选优化（--optimize，对应交接简报 §8）：

  9) settings 的注册方法(把条目加入静态 ArrayList 的唯一方法) -> 按 key 过滤，
     摘掉 CloudBackup / DailyCloudBackup / LiveAdListRefresh / PremiumSettings
     四个依赖作者服务器的死入口，避免"此手机上没有你的激活码"之类提示。

用法：
  python3 patch.py --apk TeleVip-1.7.1-release.apk
  python3 patch.py --apk official.apk --optimize --out TeleVip-1.7.1-unlocked-optimized.apk
"""
import argparse, hashlib, os, re, shutil, subprocess, sys, tempfile, zipfile

# ---------------------------------------------------------------------------
# 工具定位：优先用仓库内置的 baksmali/smali 3.0.10（确保 dex 容器格式正确、
# 体积稳定），否则回退到系统 PATH。
# ---------------------------------------------------------------------------
_HERE = os.path.dirname(os.path.abspath(__file__))
BAKSMALI_JAR = os.path.join(_HERE, 'tools', 'baksmali.jar')
SMALI_JAR = os.path.join(_HERE, 'tools', 'smali.jar')


def baksmali_cmd():
    return ['java', '-jar', BAKSMALI_JAR] if os.path.exists(BAKSMALI_JAR) else ['baksmali']


def smali_cmd():
    return ['java', '-jar', SMALI_JAR] if os.path.exists(SMALI_JAR) else ['smali']

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
CERT_SHA256 = "044e2c8aade4dbda44a2d9c40826ce1a33821fde51ade86bf0a80cad7d35c0bf"

DEAD_KEYS = ["CloudBackup", "DailyCloudBackup", "LiveAdListRefresh", "PremiumSettings"]

# 本地广告名单（赌博 / 色情AI / 垃圾推广），用于「按关键词隐藏广告」的本地化兜底
AD_KEYWORDS = [
    "赌博", "博彩", "下注", "开奖", "彩金", "赔率", "盘口", "首充", "注册送", "充值返利",
    "六合彩", "时时彩", "百家乐", "真人荷官", "棋牌", "捕鱼", "庄闲", "PG电子", "澳门赌场",
    "色情", "裸聊", "约炮", "AI脱衣", "AI换脸", "私拍", "探花", "麻豆", "蜜桃", "午夜",
    "激情", "成人", "写真", "诱惑", "福利姬",
    "加群", "领红包", "红包", "免费领取", "内部渠道", "包赢", "日赚", "躺赚", "刷单", "代刷涨粉",
    "嫩模", "USDT", "极速糖果", "赏金女王", "体育", "电竞", "提现", "一注", "存取款",
]

# 伪凭证时间：iat=0x65000000(2023-09-12)，exp/until=0xf485e680(2100-01-01)。
# 用 2100 而非 0x7fffffff(2038-01-19)，避开 32 位时间戳崖（交接简报 §7.3）。
IAT  = "0x65000000"
EXP  = "0xf485e680L"   # L 后缀 => 64 位长整型，4102416000ms = 2100-01-01


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode != 0:
        raise RuntimeError(f"命令失败: {' '.join(cmd)}\n{r.stdout}\n{r.stderr}")
    return r.stdout


def sha256(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for c in iter(lambda: f.read(1 << 20), b''):
            h.update(c)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# smali 解析：把目录里的类 -> 方法体指令序列（规范化，去行号/标签/注释）
# ---------------------------------------------------------------------------
def parse_smali_dir(smali_dir):
    """返回 { (class_name, method_decl): [norm_instr, ...] }"""
    out = {}
    for root, _, files in os.walk(smali_dir):
        for fn in files:
            if not fn.endswith('.smali'):
                continue
            cls = None
            cur = None
            buf = []
            path = os.path.join(root, fn)
            for ln in open(path, encoding='utf-8', errors='replace'):
                s = ln.strip()
                if s.startswith('.class'):
                    m = re.search(r'L([^;]+);', s)
                    cls = m.group(1) if m else s
                    continue
                if s.startswith('.method'):
                    cur = (cls, s)
                    buf = []
                    continue
                if s.startswith('.end method'):
                    if cur:
                        out[cur] = buf
                    cur = None
                    continue
                if cur is None or not s or s.startswith(('.', '#', ':')):
                    continue
                # 规范化：标签跳转只留指令助记符
                toks = s.split()
                if toks and (toks[0].startswith(('goto', 'if-')) or
                             toks[0] in ('packed-switch', 'sparse-switch')):
                    s = toks[0]
                buf.append(s)
    return out


def read_smali_file(smali_dir, cls):
    """按类名读回 smali 文件文本。类名形如 lf / com.my.televip.xposed.X。"""
    path = os.path.join(smali_dir, cls + '.smali')
    if not os.path.exists(path):
        # 支持默认包（无 /）与带包路径
        hits = []
        for root, _, files in os.walk(smali_dir):
            if cls + '.smali' in files:
                hits.append(os.path.join(root, cls + '.smali'))
        if len(hits) == 1:
            path = hits[0]
        else:
            raise KeyError(f"找不到类文件 {cls}（命中 {len(hits)} 个）")
    return open(path, encoding='utf-8', errors='replace').read(), path


def write_smali_file(smali_dir, cls, text):
    _, path = read_smali_file(smali_dir, cls)
    open(path, 'w', encoding='utf-8').write(text)


# ---------------------------------------------------------------------------
# 锚点定位
# ---------------------------------------------------------------------------
def class_contains(smali_dir, cls, needle):
    try:
        txt, _ = read_smali_file(smali_dir, cls)
    except KeyError:
        return False
    return needle in txt


def classes_containing(smali_dir, needle):
    """返回所有包含某字符串字面量的类名列表。"""
    hits = []
    for root, _, files in os.walk(smali_dir):
        for fn in files:
            if not fn.endswith('.smali'):
                continue
            path = os.path.join(root, fn)
            rel = os.path.relpath(path, smali_dir)
            cls = rel[:-6].replace(os.sep, '/')
            if needle in open(path, encoding='utf-8', errors='replace').read():
                hits.append(cls)
    return hits


def class_methods(smali_dir, cls):
    """返回某类的全部方法声明列表（含 .method 行原文）。"""
    txt, _ = read_smali_file(smali_dir, cls)
    return re.findall(r'^\.method\b.*$', txt, flags=re.M)


def method_exists(smali_dir, cls, sig_re):
    for decl in class_methods(smali_dir, cls):
        if re.search(sig_re, decl):
            return True
    return False


def locate(smali_dir):
    """按锚点定位全部类，返回 dict。"""
    # 1) 凭证类：唯一含 "re-televip-account"
    cred = classes_containing(smali_dir, 're-televip-account')
    assert len(cred) == 1, f"凭证类锚点命中 {len(cred)} 个: {cred}"
    cred = cred[0]

    # 2) 高级版子系统：含 "PremiumPass" 且含返回 L<cred>; 的方法（方法名随版本漂移，不写死）
    premium = None
    for c in classes_containing(smali_dir, 'PremiumPass'):
        if method_exists(smali_dir, c, rf'\.method\s+public\s+static\s+[A-Za-z_$][\w$]*\(\)L{re.escape(cred)};'):
            premium = c
            break
    assert premium, "未找到高级版子系统类（PremiumPass + 返回凭证类的方法）"

    # 3) 盗版判决：唯一含判决 SharedPreferences 键（1.6~2.0.11 为 "CloneKillVerdict"，2.1.1 起改 "TeleVipV1At"）
    judge = classes_containing(smali_dir, 'TeleVipV1At')
    if not judge:
        judge = classes_containing(smali_dir, 'CloneKillVerdict')
    assert len(judge) == 1, f"判决类锚点命中 {len(judge)} 个: {judge}"
    judge = judge[0]

    # 4) 通知弹窗：唯一含通知日志标记（1.6~2.0.11 为 "n0t1ce"，2.1.1 起改 "cn: dialog skipped"）
    notify = classes_containing(smali_dir, 'cn: dialog skipped')
    if not notify:
        notify = classes_containing(smali_dir, 'n0t1ce')
    assert len(notify) == 1, f"通知类锚点命中 {len(notify)} 个: {notify}"
    notify = notify[0]

    # 5) 构建身份：唯一含 "build identity"
    identity = classes_containing(smali_dir, 'build identity')
    assert len(identity) == 1, f"身份类锚点命中 {len(identity)} 个: {identity}"
    identity = identity[0]

    # 6) 设置注册：同时含 4 个死入口 key
    settings = None
    for c in classes_containing(smali_dir, 'CloudBackup'):
        if all(class_contains(smali_dir, c, k) for k in DEAD_KEYS):
            settings = c
            break
    assert settings, "未找到设置注册类（需同时含 4 个死入口 key）"

    return {
        'cred': cred,
        'premium': premium,
        'judge': judge,
        'notify': notify,
        'identity': identity,
        'settings': settings,
    }


# ---------------------------------------------------------------------------
# 方法体替换
# ---------------------------------------------------------------------------
def replace_method(text, header, new_body):
    lines = text.splitlines(keepends=True)
    start = None
    for i, ln in enumerate(lines):
        if ln.strip() == header.strip():
            start = i
            break
    if start is None:
        raise KeyError(f"未找到方法: {header}")
    end = None
    for j in range(start + 1, len(lines)):
        if lines[j].strip() == '.end method':
            end = j
            break
    if end is None:
        raise KeyError(f"方法缺少 .end method: {header}")
    body = [header + '\n'] + ['    ' + x + '\n' for x in new_body.splitlines()] + ['.end method\n']
    lines[start:end + 1] = body
    return ''.join(lines)


def find_method_decl(smali_dir, cls, sig_re):
    """按正则找方法声明行（原样返回）。"""
    for decl in class_methods(smali_dir, cls):
        if re.search(sig_re, decl):
            return decl
    raise KeyError(f"{cls} 中找不到匹配 {sig_re} 的方法")


# ---------------------------------------------------------------------------
# 补丁体生成
# ---------------------------------------------------------------------------
def body_ret_z(v):
    return f".registers 1\nconst/4 v0, 0x{v:x}\nreturn v0"


def parse_param_types(params_str):
    """把 smali 参数串拆成类型列表：'Ljava/lang/String;JJJLjava/util/Set;' -> [..]"""
    types = []
    i = 0
    while i < len(params_str):
        c = params_str[i]
        if c == 'L':
            j = params_str.index(';', i)
            types.append(params_str[i:j + 1])
            i = j + 1
        elif c == '[':
            j = i
            while j < len(params_str) and params_str[j] == '[':
                j += 1
            if j < len(params_str) and params_str[j] == 'L':
                j = params_str.index(';', j) + 1
            else:
                j += 1
            types.append(params_str[i:j])
            i = j
        else:
            types.append(c)
            i += 1
    return types


def find_cred_ctor(smali_dir, cred):
    """找到凭证类的 public <init> 构造函数，返回参数类型串（不含括号）。"""
    for decl in class_methods(smali_dir, cred):
        if '.method public constructor <init>' in decl:
            m = re.search(r'<init>\(([^)]*)\)', decl)
            return m.group(1)
    raise KeyError(f"{cred} 无 public <init> 构造")


def find_cred_getter(smali_dir, cls, cred):
    """在 premium 类中找「返回 L<cred>; 且读取 'PremiumPass' 字符串」的静态方法。

    这是『取凭证对象』，R8 会重排方法名（1.7/1.7.1 叫 i，1.8 叫 h），
    所以不能按名字找，按「返回类型 + 读取 PremiumPass」的行为找。
    """
    txt, _ = read_smali_file(smali_dir, cls)
    for m in re.split(r'(?=^\.method\s)', txt, flags=re.M):
        if not m.strip().startswith('.method'):
            continue
        decl = m.splitlines()[0]
        if (re.search(rf'\.method\s+public\s+static\s+[A-Za-z_$][\w$]*\(\)L{re.escape(cred)};', decl)
                and 'PremiumPass' in m):
            return decl
    raise KeyError(f"{cls} 中找不到读取 PremiumPass 的凭证 getter")


def body_fake_cred(cred, params):
    """按凭证类构造签名生成伪证：String->sub 占位 / 首个 long=iat / 后续 long=exp / Set=null。"""
    ptypes = parse_param_types(params)
    ins = []
    reg = 1
    first_long = True
    for t in ptypes:
        if t == 'J':
            ins.append(f'const-wide v{reg}, {IAT if first_long else EXP}')
            first_long = False
            reg += 2
        elif t == 'Ljava/lang/String;':
            ins.append(f'const-string v{reg}, "sub_0000000000000000000000"')
            reg += 1
        else:  # Set / int / bool / 其它引用 → null/0
            ins.append(f'const/4 v{reg}, 0x0')
            reg += 1
    last = reg - 1
    return (f".registers {reg}\n"
            + '\n'.join(ins) + "\n"
            f"new-instance v0, L{cred};\n"
            f"invoke-direct/range {{v0 .. v{last}}}, L{cred};-><init>({params})V\n"
            "return-object v0")


def body_return_void():
    return ".registers 0\nreturn-void"


def body_identity():
    return f'.registers 1\nconst-string v0, "{CERT_SHA256}"\nreturn-object v0'


# ---------------------------------------------------------------------------
# 核心解锁补丁
# ---------------------------------------------------------------------------
def apply_ad_localization(smali_dir):
    """把「按关键词隐藏广告」的本地名单兜底，从内置空名单换成赌博/色情AI关键词。

    原逻辑：e0.l() 读 AdKeywordListText；为空时用 String.join("\\n", Lxm;->b) 兜底。
    这里把兜底替换为内置关键词列表，使广告隐藏不依赖作者服务器。
    """
    classes = classes_containing(smali_dir, 'AdKeywordListText')
    pat = re.compile(
        r'const-string v0, "\\n"\s*'
        r'(?:\.line\s+\d+\s*)*'
        r'sget-object v1, L[^;]+;->b:\[Ljava/lang/String;\s*'
        r'(?:\.line\s+\d+\s*)*'
        r'invoke-static \{v0, v1\}, Ljava/lang/String;->join\(Ljava/lang/CharSequence;\[Ljava/lang/CharSequence;\)Ljava/lang/String;\s*'
        r'(?:\.line\s+\d+\s*)*'
        r'move-result-object v0'
    )
    # 多个类含该字符串，取真正带 String.join 兜底的那个（广告引擎）
    cls = None
    for c in classes:
        txt, _ = read_smali_file(smali_dir, c)
        if pat.search(txt):
            cls = c
            break
    assert cls, "未找到广告引擎类（AdKeywordListText + String.join 兜底）"
    kw = "\\n".join(AD_KEYWORDS)
    # 用 lambda 替换，避免 re.sub 对替换串里的 \n 做转义（会变成真换行导致 smali 非法）
    txt2, n = pat.subn(lambda m: 'const-string v0, "' + kw + '"', txt)
    assert n == 1, f"广告名单兜底替换次数异常: {n}"
    write_smali_file(smali_dir, cls, txt2)
    decl = find_method_decl(smali_dir, cls, r'\.method\s+public\s+static\s+[A-Za-z_$][\w$]*\(\)Ljava/util/List;')
    print(f"  - {cls}.{decl.split()[-1]} 本地广告名单兜底 -> 内置 {len(AD_KEYWORDS)} 个关键词")
    return (cls, decl)


def apply_ad_gate(smali_dir):
    """广告关键词过滤的开关 e0.f()Z 恒真。

    原逻辑：f() = (h7.B && B.b()) || (h7.T && T.b())，任一设置开关没开就整条过滤链空转，
    用户「按关键词隐藏广告」看起来没效果多半是这个门没开。直接恒真，名单本地化才真正生效。
    """
    txt, _ = read_smali_file(smali_dir, 'e0')
    m = re.search(r'\.method\s+public\s+static\s+f\(\)Z.*?\.end method', txt, re.S)
    assert m, "未找到 e0.f()Z"
    body = (
        ".method public static f()Z\n"
        "    .registers 1\n"
        "    const/4 v0, 0x1\n"
        "    return v0\n"
        ".end method\n"
    )
    txt2 = txt[:m.start()] + body + txt[m.end():]
    write_smali_file(smali_dir, 'e0', txt2)
    print("  - e0.f()Z 广告过滤开关 -> 恒真")
    decl = find_method_decl(smali_dir, 'e0', r'\.method\s+public\s+static\s+f\(\)Z')
    return ('e0', decl)


def apply_ad_caption(smali_dir):
    """广告正文往往放在图片/视频的 caption 里，而原过滤只读 message 正文 + 实体 + 按钮。

    在 j() 匹配前把 media.caption.message 文本也拼进待匹配串，图片/视频广告才能命中关键词。
    """
    classes = classes_containing(smali_dir, 'AdKeywordListText')
    cls = None
    for c in classes:
        txt, _ = read_smali_file(smali_dir, c)
        if 'const-string v6, "rows"' in txt and 'const-string v8, "buttons"' in txt:
            cls = c
            break
    assert cls, "未找到广告匹配方法 j()（rows+buttons 提取）"
    L = 'L' + cls + ';'
    block = (
        '\n'
        '    # [ReTeleVip] 追加媒体 caption，图片/视频广告正文在 caption 里也能命中关键词\n'
        '    sget-object v9, ' + L + '->e:Ljava/lang/reflect/Field;\n'
        '    if-eqz v9, :capt_done\n'
        '    invoke-virtual {v9, p0}, Ljava/lang/reflect/Field;->get(Ljava/lang/Object;)Ljava/lang/Object;\n'
        '    move-result-object v9\n'
        '    if-eqz v9, :capt_done\n'
        '    invoke-virtual {v9}, Ljava/lang/Object;->getClass()Ljava/lang/Class;\n'
        '    move-result-object v10\n'
        '    const-string v11, "caption"\n'
        '    invoke-static {v10, v11}, ' + L + '->p(Ljava/lang/Class;Ljava/lang/String;)Ljava/lang/reflect/Field;\n'
        '    move-result-object v10\n'
        '    if-eqz v10, :capt_done\n'
        '    invoke-virtual {v10, v9}, Ljava/lang/reflect/Field;->get(Ljava/lang/Object;)Ljava/lang/Object;\n'
        '    move-result-object v9\n'
        '    if-eqz v9, :capt_done\n'
        '    invoke-virtual {v9}, Ljava/lang/Object;->getClass()Ljava/lang/Class;\n'
        '    move-result-object v10\n'
        '    const-string v11, "message"\n'
        '    invoke-static {v10, v11}, ' + L + '->p(Ljava/lang/Class;Ljava/lang/String;)Ljava/lang/reflect/Field;\n'
        '    move-result-object v10\n'
        '    if-eqz v10, :capt_done\n'
        '    invoke-virtual {v10, v9}, Ljava/lang/reflect/Field;->get(Ljava/lang/Object;)Ljava/lang/Object;\n'
        '    move-result-object v9\n'
        '    instance-of v10, v9, Ljava/lang/String;\n'
        '    if-eqz v10, :capt_done\n'
        '    check-cast v9, Ljava/lang/String;\n'
        '    invoke-virtual {v1, v9}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;\n'
        '    :capt_done\n'
    )
    pat = re.compile(
        r'(invoke-virtual \{v1, v2\}, Ljava/lang/StringBuilder;->append\(Ljava/lang/String;\)Ljava/lang/StringBuilder;\s*'
        r'(?:\.line\s+\d+\s*)*'
        r')(invoke-virtual \{v1\}, Ljava/lang/StringBuilder;->toString\(\)Ljava/lang/String;)'
    )
    txt2, n = pat.subn(lambda m: m.group(1) + block + m.group(2), txt)
    assert n == 1, f"caption 注入点未命中: {n}"
    write_smali_file(smali_dir, cls, txt2)
    print(f"  - {cls}.j() 追加 media.caption 文本提取")
    decl = find_method_decl(smali_dir, cls, r'\.method\s+public\s+static\s+j\(Ljava/lang/Object;Ljava/util/List;Ljava/util/List;I\)Z')
    return (cls, decl)


def apply_core_patches(smali_dir, loc):
    cred = loc['cred']
    premium = loc['premium']

    # 凭证 getter：按行为定位（返回 L<cred>; 且读 "PremiumPass"），构造函数签名动态发现
    getter_decl = find_cred_getter(smali_dir, premium, cred)
    ctor_params = find_cred_ctor(smali_dir, cred)
    fake = body_fake_cred(cred, ctor_params)

    txt, _ = read_smali_file(smali_dir, premium)
    txt = replace_method(txt, getter_decl, fake)
    write_smali_file(smali_dir, premium, txt)
    print(f"  - {premium}.{getter_decl.split()[-1]:40} 凭证 getter -> 伪证(签名 {ctor_params})")
    results = [(premium, getter_decl)]

    patches = [
        (premium, r'\.method\s+public\s+static\s+d\(\)Z',
         body_ret_z(1), '高级版子系统可用 -> 恒 true'),
        (premium, r'\.method\s+public\s+static\s+q\(\)Z',
         body_ret_z(1), '已订阅 -> 恒 true'),
        (loc['judge'], r'\.method\s+public\s+static\s+a\(\)Z',
         body_ret_z(0), '判决查询 -> 恒 false'),
        (loc['judge'], r'\.method\s+public\s+static\s+b\(\)Z',
         body_ret_z(0), '判决入口(带弹窗) -> 恒 false'),
        (loc['judge'], r'\.method\s+public\s+static\s+[A-Za-z_$][\w$]*\(Ljava/lang/String;\)Z',
         body_ret_z(0), '接收判决 -> 不采信/不落盘'),
        (loc['notify'], r'\.method\s+public\s+static\s+d\(\)V',
         body_return_void(), '通知弹窗本体 -> return-void'),
        (loc['identity'], r'\.method\s+public\s+static\s+d\(\)Ljava/lang/String;',
         body_identity(), '构建身份 -> 官方证书 SHA-256'),
    ]
    for cls, sig_re, body, desc in patches:
        decl = find_method_decl(smali_dir, cls, sig_re)
        txt, _ = read_smali_file(smali_dir, cls)
        txt = replace_method(txt, decl, body)
        write_smali_file(smali_dir, cls, txt)
        print(f"  - {cls}.{decl.split()[-1]:40} {desc}")
        results.append((cls, decl))
    return results


# ---------------------------------------------------------------------------
# 可选优化：隐藏死入口
# ---------------------------------------------------------------------------
def _find_register_method(smali_dir, settings):
    """在设置类中找『把条目 add 进静态 ArrayList 的唯一注册方法』。

    特征：方法体含 `sget-object <r>, L<settings>;-><f>:Ljava/util/ArrayList;`
    且 `invoke-virtual {<r>, p0}, Ljava/util/ArrayList;->add`。
    """
    txt, _ = read_smali_file(smali_dir, settings)
    # 找到静态 ArrayList 字段名（.field public static final a:Ljava/util/ArrayList;）
    mf = re.search(r'\.field\s+[^\n]*static[^\n]*?([A-Za-z_$][\w$]*):Ljava/util/ArrayList;', txt)
    assert mf, "设置类中无静态 ArrayList 字段"
    field = mf.group(1)

    # 逐方法判断：注册方法 = 把参数 add 进该静态 ArrayList 的唯一方法
    methods = re.split(r'(?=^\.method\s)', txt, flags=re.M)
    for m in methods:
        if not m.strip().startswith('.method'):
            continue
        if f'L{settings};->{field}:Ljava/util/ArrayList;' in m and \
           'Ljava/util/ArrayList;->add(Ljava/lang/Object;)Z' in m:
            # 提取条目类型（首个引用类型参数）
            decl = m.splitlines()[0]
            pm = re.search(r'\(([^)]*)\)', decl)
            ref = re.findall(r'L([^;]+);', pm.group(1))
            assert ref, f"注册方法无引用类型参数: {decl}"
            item = ref[0]
            # 条目类的 key 字段：第一个非 static 的 String 实例字段
            item_txt, _ = read_smali_file(smali_dir, item)
            kf = re.search(r'\.field\s+(?!static)[^\n]*?([A-Za-z_$][\w$]*):Ljava/lang/String;', item_txt)
            assert kf, f"条目类 {item} 无实例 String 字段"
            keyfield = kf.group(1)
            return decl, item, keyfield, field
    raise AssertionError("未找到设置注册方法")


def apply_dead_entry_filter(smali_dir, loc):
    settings = loc['settings']
    decl, item, keyfield, _ = _find_register_method(smali_dir, settings)

    # 构造过滤后的注册方法体：
    # 命中任一死入口 key -> 直接 return（不加入列表）；
    # 全部未命中       -> 落到 add（正常注册）。
    # 注意必须是 if-nez（命中才跳走），if-eqz 会把整个列表清空。
    checks = []
    for k in DEAD_KEYS:
        checks.append(
            f'const-string v1, "{k}"\n'
            f'invoke-virtual {{v0, v1}}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z\n'
            f'move-result v1\n'
            f'if-nez v1, :cond_skip'
        )
    body = (
        ".registers 3\n"
        f"iget-object v0, p0, L{item};->{keyfield}:Ljava/lang/String;\n"
        + '\n'.join(checks) + "\n"
        f"sget-object v0, L{settings};->a:Ljava/util/ArrayList;\n"
        f"invoke-virtual {{v0, p0}}, Ljava/util/ArrayList;->add(Ljava/lang/Object;)Z\n"
        ":cond_skip\n"
        "return-void"
    )
    # 回归自检：命中死入口才跳走(if-nez)，否则会把整个列表清空（模块入口也随之消失）。
    assert 'if-nez v1, :cond_skip' in body, "死入口过滤方向错误：应为 if-nez（命中才跳过）"
    assert 'if-eqz' not in body, "死入口过滤方向错误：出现了 if-eqz"
    txt, _ = read_smali_file(smali_dir, settings)
    txt = replace_method(txt, decl, body)
    write_smali_file(smali_dir, settings, txt)
    print(f"  - {settings}.{decl.split()[-1]:40} 隐藏死入口(4 个 key 过滤)")
    return [(settings, decl)]


# ---------------------------------------------------------------------------
# 指令级校验
# ---------------------------------------------------------------------------
def verify(orig_dir, patched_dir, expect_methods):
    a = parse_smali_dir(orig_dir)
    b = parse_smali_dir(patched_dir)
    changed = {k for k in set(a) | set(b) if a.get(k) != b.get(k)}
    expect = set()
    for cls, sig in expect_methods:
        expect.add((cls, sig.split('(')[0]))   # 只比类 + 方法名
    ok = True
    for cls, sig in sorted(changed):
        key = (cls, sig.split('(')[0])
        flag = 'OK ' if key in expect else '!! '
        if flag.startswith('!!'):
            ok = False
        print(f"    {flag}{cls}::{sig}")
    if not ok:
        print("    [警告] 出现预期外的改动")
    return ok, changed


# ---------------------------------------------------------------------------
# 组装 / 对齐 / 签名
# ---------------------------------------------------------------------------
def assemble_apk(official_apk, new_dex, out, work):
    tmp = os.path.join(work, 'unsigned.apk')
    with zipfile.ZipFile(official_apk) as zin, \
         zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as zout:
        for it in zin.infolist():
            data = zin.read(it.filename)
            if it.filename == 'classes.dex':
                data = open(new_dex, 'rb').read()
            zout.writestr(it, data)
    aligned = os.path.join(work, 'aligned.apk')
    run(['zipalign', '-f', '4', tmp, aligned])

    # 稳定签名 key：优先复用仓库内的 release.jks（保证可覆盖升级），否则生成一次并存盘。
    ks = os.path.join(_HERE, 'keys', 'release.jks')
    if not os.path.exists(ks):
        os.makedirs(os.path.dirname(ks), exist_ok=True)
        run(['keytool', '-genkeypair', '-alias', 'televip', '-keyalg', 'RSA',
             '-keysize', '2048', '-validity', '10950', '-keystore', ks,
             '-storepass', 'televip', '-keypass', 'televip',
             '-dname', 'CN=ReTeleVip Unlocked'])
    run(['apksigner', 'sign', '--ks', ks, '--ks-pass', 'pass:televip',
         '--ks-key-alias', 'televip', '--key-pass', 'pass:televip',
         '--min-sdk-version', '27',
         '--v1-signing-enabled', 'true', '--v2-signing-enabled', 'true',
         '--v3-signing-enabled', 'true',
         '--out', out, aligned])
    return out


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--apk', required=True, help='官方 APK 路径')
    ap.add_argument('--out', default=None, help='输出 APK 路径')
    ap.add_argument('--optimize', action='store_true', help='额外应用死入口隐藏优化')
    ap.add_argument('--work', default=None, help='工作目录（默认临时目录）')
    ap.add_argument('--keep-work', action='store_true', help='保留工作目录')
    args = ap.parse_args()

    work = args.work or tempfile.mkdtemp(prefix='televip-anchor-')
    os.makedirs(work, exist_ok=True)
    smali_orig = os.path.join(work, 'smali_orig')
    smali_patch = os.path.join(work, 'smali_patch')
    dex_dir = os.path.join(work, 'dex')
    os.makedirs(dex_dir, exist_ok=True)

    print(f"[*] 官方 APK: {args.apk}  sha256={sha256(args.apk)[:16]}")

    with zipfile.ZipFile(args.apk) as z:
        assert 'classes.dex' in z.namelist(), 'APK 缺少 classes.dex'
        z.extract('classes.dex', dex_dir)
    dex = os.path.join(dex_dir, 'classes.dex')

    print("[*] baksmali 反编译 ...")
    run(baksmali_cmd() + ['d', dex, '-o', smali_orig])
    if os.path.exists(smali_patch):
        shutil.rmtree(smali_patch)
    shutil.copytree(smali_orig, smali_patch)

    print("[*] 锚点定位类 ...")
    loc = locate(smali_patch)
    for k, v in loc.items():
        print(f"    {k:10} -> {v}")

    expect = []
    print("[*] 应用核心解锁补丁:")
    core = apply_core_patches(smali_patch, loc)
    expect += [(c, decl) for c, decl in core]

    # 广告名单本地化（默认开启，不依赖作者服务器）
    print("[*] 应用广告名单本地化:")
    expect += [apply_ad_localization(smali_patch)]
    print("[*] 广告过滤开关恒真:")
    expect += [apply_ad_gate(smali_patch)]
    # NOTE: apply_ad_caption 已停用 —— 内联注入 j() 复用了 v9/v10/v11 寄存器，
    # 与 j() 后半段把这些寄存器当 List 用冲突，触发 java.lang.VerifyError 导致闪退。
    # 重新实现需改成独立静态 helper 方法（独立寄存器帧），勿内联。

    if args.optimize:
        print("[*] 应用优化：隐藏死入口")
        opt = apply_dead_entry_filter(smali_patch, loc)
        expect += [(c, decl) for c, decl in opt]

    print("[*] 指令级校验改动范围:")
    ok, changed = verify(smali_orig, smali_patch, expect)
    if not ok:
        print("[!] 补丁范围异常，终止")
        sys.exit(2)
    print(f"    共改动 {len(changed)} 个方法")

    new_dex = os.path.join(work, 'classes_new.dex')
    print("[*] smali 编译新 dex ...")
    # --api 26 => dex 038 容器；避免 --api 35 生成的 041 格式(交接简报 §5.2)
    run(smali_cmd() + ['assemble', '-a', '26', smali_patch, '-o', new_dex])
    print(f"    dex: {os.path.getsize(new_dex)} 字节")

    out = args.out or os.path.join(os.getcwd(), 'TeleVip-unlocked-optimized.apk')
    print("[*] 组装 / 对齐 / 签名 ...")
    assemble_apk(args.apk, new_dex, out, work)

    print("[*] 校验签名 / 对齐:")
    run(['apksigner', 'verify', '--verbose', out])
    run(['zipalign', '-c', '-p', '4', out])

    print(f"\n[完成] {out}")
    print(f"       sha256 = {sha256(out)}")
    if args.keep_work:
        print(f"       工作目录 = {work}")


if __name__ == '__main__':
    main()
