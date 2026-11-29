"""11-29：Codex 按量付费时的官方价估算（usage_p.codex_price / codex_cost / merge 后重算）。纯计算，不读任何真实记录。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import usage_p as UP  # noqa: E402

FAIL = []


def check(c, m):
    print(('通过 ' if c else '失败 ') + m)
    if not c:
        FAIL.append(m)


def rec(model, inp, cached, out, reasoning=0, cw=0):
    """和 usage_p 的 Codex 记录同一口径：R_U = input - cached - cache_write，R_O 含思考 token。"""
    r = [0] * 12
    r[UP.R_MODEL], r[UP.R_U], r[UP.R_C], r[UP.R_CW], r[UP.R_O], r[UP.R_R] = model, inp - cached - cw, cached, cw, out, reasoning
    r[UP.R_COST] = None
    return r


def main():
    check(UP.codex_price('gpt-6.1-sol') == (2, 10, 0.10), '查价：精确匹配')
    check(UP.codex_price('GPT-6-Astra-High') == (10, 50, 1), '查价：大小写、去掉思考档位后缀')
    check(UP.codex_price('codex-auto-review') is None and UP.codex_price('') is None, '查不到：返回 None（未定价）')
    # 对照：gpt-6.1-sol 输入 362,759,014（含缓存 354,467,072）、输出 870,044 → 约 $60.73
    c, saved = UP.codex_cost(rec('gpt-6.1-sol', 362_759_014, 354_467_072, 870_044, reasoning=500_000))
    check(abs(c - 60.73) < 0.01, f'费用：未缓存×输入价＋缓存×缓存价＋输出×输出价，思考 token 不另算（{c:.2f}）')
    check(abs(saved - 354_467_072 * 1.9 / 1e6) < 1e-6, '缓存省下的钱：缓存 token ×（输入价 − 缓存价）')
    check(UP.codex_cost(rec('unknown-model', 100, 0, 10)) is None, '未知模型：不算钱')
    # 合并副本：token 取大后，带定价的记录按合并后的 token 重算
    a = rec('gpt-6.1-sol', 1_000_000, 0, 0) + [None, None]
    a[UP.A_LIST], a[UP.A_SAVED] = UP.codex_cost(a)
    b = rec('gpt-6.1-sol', 2_000_000, 0, 0)
    m = UP.merge_usage_copies(a, b)
    check(abs(m[UP.A_LIST] - 4.0) < 1e-9, f'合并副本后按合并后的 token 重算费用（{m[UP.A_LIST]}）')
    print('全部通过' if not FAIL else f'失败 {len(FAIL)} 项：' + '；'.join(FAIL))


if __name__ == '__main__':
    main()
