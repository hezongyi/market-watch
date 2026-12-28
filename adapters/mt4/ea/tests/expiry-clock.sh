#!/usr/bin/env bash
# Compile the EA's pure clock arithmetic as constant expressions (no terminal).
set -euo pipefail
cd "$(dirname "$0")"
{
  echo '#define MathRound __builtin_round'
  echo '#define MathAbs __builtin_fabs'
  sed -n '/^bool DemoBrokerOffset(/,/^}/p' ../MW_DWX_Server_MT4.mq4 | sed '1s/^/constexpr /'
  cat <<'CPP'
constexpr bool check(long offset, long lag, bool allowed) {
    long result = 0;
    const long utc = 1798414524;
    const bool valid = DemoBrokerOffset(utc + offset - lag, utc, result);
    return valid == allowed && (!valid || result == offset);
}
static_assert(check(7200, 1, true));
static_assert(check(7200, 15, true));
static_assert(check(10800, 0, true));
static_assert(check(-18000, 2, true));
static_assert(check(50400, 0, true));
static_assert(check(51300, 0, false));
static_assert(check(7200, 16, false));
static_assert(check(7200, -16, false));
CPP
} | "${CXX:-c++}" -std=c++17 -x c++ -fsyntax-only -
