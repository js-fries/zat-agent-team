#!/bin/bash
# equalize_panes.sh — 把同一橫排的所有非 plugin pane 寬度自動均分（MAIN + 隊員等寬）
# [claude code 2026-05-30] 取代 _resize_main_to_priority 的 MAIN 放大邏輯（使用者要求：新增隊員自動平均畫面）
# 用法：source 後呼叫  equalize_panes <ZJ_BIN> <SESSION> <N>
#   N = 橫排中 pane 總數（含 MAIN）。只靠 move-focus + resize，不依賴 pane-id/name 匹配。
# 原理：zellij resize 每步 ~5%，increase/decrease right 對右鄰居借/還。
#   由最左 pane 起，逐一調到 target=100/N%（adjust 右邊界），最後一個自動補齊。

equalize_panes() {
    local ZJ="$1"; local SESS="$2"
    local STEP=5  # zellij 每次 resize 約 5%

    # 解析 dump-layout 中 vertical-split 內的 pane 尺寸（左→右順序），只取有 size 的命令 pane
    # plugin pane 是 size=1 / size=2（無引號無 %），只有 MAIN/隊員 是 size="NN%"，天然排除
    _sizes() {
        "$ZJ" --session "$SESS" action dump-layout 2>/dev/null | \
            grep -oE 'size="[0-9]+%"' | grep -oE '[0-9]+'
    }

    # 單趟均分：由最左 pane 起，逐一把前 N-1 個調到 target（最後一個自動補齊）
    _one_pass() {
        local nn="$1" tgt="$2"
        local k
        for k in $(seq 1 "$nn"); do
            "$ZJ" --session "$SESS" action move-focus left 2>/dev/null
        done
        local i
        for i in $(seq 1 $((nn - 1))); do
            local cur
            cur=$(_sizes | sed -n "${i}p")
            [ -z "$cur" ] && cur=$tgt
            local delta=$(( tgt - cur ))
            local steps=$(( (delta < 0 ? -delta : delta + STEP/2) / STEP ))
            local dir="decrease"
            [ "$delta" -gt 0 ] && dir="increase"
            local s
            for s in $(seq 1 "$steps" 2>/dev/null); do
                [ "$steps" -le 0 ] && break
                "$ZJ" --session "$SESS" action resize "$dir" right 2>/dev/null
            done
            "$ZJ" --session "$SESS" action move-focus right 2>/dev/null
        done
    }

    # N 可能在第一趟後因 settle 變動 → 每趟重數。最多 3 趟，已均衡(max-min<=STEP)就提早結束。
    # [claude code 2026-05-31] 多趟 + 提早收斂：解決 cmd_add 結尾呼叫時隊員仍在啟動、第一趟被干擾的時序問題。
    local pass
    for pass in 1 2 3; do
        local N; N=$(_sizes | grep -c .)
        { [ -z "$N" ] || [ "$N" -lt 2 ]; } && return 0
        local target=$(( 100 / N ))
        _one_pass "$N" "$target"
        # 收斂檢查：max-min <= STEP 視為已均勻
        local mn mx
        mn=$(_sizes | sort -n | head -1); mx=$(_sizes | sort -n | tail -1)
        [ -n "$mn" ] && [ -n "$mx" ] && [ $(( mx - mn )) -le "$STEP" ] && break
    done
}
