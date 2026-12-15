# 一次性冒烟: 通配符/后定义优先/遮蔽告警 (跑完即删)
import sys

sys.path.insert(0, "tasks/coldstart_test")
import main  # noqa: E402

# 1) 后定义优先: 兑底/前缀在前, 更精确在后 → 后者生效; 无遮蔽警告
rules, probs = main.parse_frame_rules(
    "*: index 1\ncom.example.*: max 3\ncom.example.app: bigger 50")
assert probs == [], probs
assert main.resolve_frame_rule(rules, "com.other.x")[:1] == ("index",)  # 裸*
assert main.resolve_frame_rule(rules, "com.example.app")[:2] == \
    ("first_vsync_over_n", 50.0)        # 最 precise 且定义最后 → 赢
assert main.resolve_frame_rule(rules, "com.example.app1")[:1] == ("max_first_n_vsync",)  # 前缀规则赢过裸*

# 2) 精确在前、通配符在后 → 通配符赢 (后定义优先) + 遮蔽告警:
#    尾部裸 '*' 会吞掉一切在先定义的规则 —— 正是告警要拦截的误配
rules, probs = main.parse_frame_rules(
    "com.example.app: index 2\ncom.example.*: max 5\n*: index 1")
assert len(probs) == 1 and "com.example.app" in probs[0], probs
assert main.resolve_frame_rule(rules, "com.example.app")[:1] == ("index",)
assert main.resolve_frame_rule(rules, "com.anything")[:1] == ("index",)

# 3) 通配符在前、精确在后 → 精确赢且无告警 (后定义优先的正当用法)
rules, probs = main.parse_frame_rules("com.example.*: max 5\ncom.example.app: bigger 80")
assert probs == [], probs
assert main.resolve_frame_rule(rules, "com.example.app")[:2] == \
    ("first_vsync_over_n", 80.0)

# 4) 全角冒号/无空格/行尾注释/重复同模式 (后者生效)
rules, probs = main.parse_frame_rules(
    "com.a：first\ncom.a:index 3 # note # 双井号\ncom.b:badmeth\ncom.c:index")
assert probs and "未知方法" in probs[0], probs
assert main.resolve_frame_rule(rules, "com.a") == ("index", 16.7, 5, 3)
assert main.resolve_frame_rule(rules, "com.c") == ("index", 16.7, 5, 1)  # index 缺省=1

# 5) 空规则表 → 一切 earliest
assert main.resolve_frame_rule([], "any.pkg") == ("earliest", 16.7, 5, 1)
assert main.resolve_frame_rule(None, "any.pkg") == ("earliest", 16.7, 5, 1)

# 6) 遮蔽警告的「通配压通配」不误报 (只警告精确被压)
_, probs = main.parse_frame_rules("com.*: first\ncom.example.*: max 5")
assert probs == [], probs

# 7) earliest 不再是用户可写方法 (未命中自动走现口径, 与 index 1 一致)
_, probs = main.parse_frame_rules("com.x: earliest\ncom.y: orig")
assert len(probs) == 2 and all("未知方法" in p for p in probs), probs

print("WILDCARD_RULES_OK")
