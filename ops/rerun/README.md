# 日次ジョブの再実行（finance-dwh-rerun）

Mac Mini の日次ジョブ（`finance-dwh-transform` → `finance-dwh-mart-transfer`）を、GitHub Actions の
`finance-dwh-rerun.yml` から再実行する仕組み（2026-12-21追加）。Actions 画面から、または Claude Duet が
GitHub API（workflow_dispatch）で起動する。

```
Claude Duet / Actions 画面 ──(workflow_dispatch)──> GitHub のランナー（ubuntu-latest）
                                                      │ Tailscale（tag:ci）で tailnet に入る（deploy と同じ）
                                                      │ ssh dwhrerun@Mac Mini  ready / start / status / log
                                                      ▼
                                 Mac Mini: dwh-rerun-gate → sudo dwh-rerun-helper → systemctl start
```

## できること・できないこと

| | |
|---|---|
| 動かせるもの | `/etc/dwh-rerun/jobs.conf` に書いたユニットだけ（transform と mart-transfer） |
| dwhrerun ユーザーが頼めること | `ready`（起動完了か）/ `start` / `status` / `log`（その実行のログ末尾）の4つだけ。stop・シェル・ファイルの読み出しはできない |
| すでに動いているとき | 2回目は始めず、その実行の終わりを待つ（systemd と同じ）。タイマーが `Persistent=true` なので、朝の実行を逃した日に起動すると transform が自動で始まるが、その回に合流する |
| `daily` | transform が成功したときだけ mart-transfer を始める |
| 日次ジョブの時間帯（03:30-06:15 JST） | 何もせずに失敗で終わる（04:00-06:00 の通電枠・日次ジョブと重ねない） |
| 待ち時間の上限（既定90分）を過ぎたとき | ジョブは止めず、ワークフローだけ失敗にする |
| 電源 | 扱わない。Mac Mini が起動していること（finance-tools の `power` ワークフローで先に up する） |
| ログ | 既定では出さない（`log_lines=0`）。**このリポジトリは公開なので、Actions のログも公開される**。`log_lines` を指定すると、その実行の journal の末尾を Actions のログとサマリーに出す。使うのは、transform のログに秘密情報が出ないことを確かめてから |

フォークからの PR では、この workflow_dispatch のワークフローは動かず、Secrets も渡らない。

## ファイル

| ファイル | 置き場所 | 内容 |
|---|---|---|
| `dwh_rerun_helper.py` | Mac Mini `/usr/local/bin/dwh-rerun-helper`（root 755） | root で動く本体。標準ライブラリのみ |
| `dwh-rerun-gate` | Mac Mini `/usr/local/bin/dwh-rerun-gate`（root 755） | sshd の ForceCommand。4つの動詞と英小文字・数字・ハイフンだけを helper に渡す |
| `sudoers-dwh-rerun` | Mac Mini `/etc/sudoers.d/dwh-rerun`（440） | dwhrerun は helper だけを sudo できる |
| `sshd-dwh-rerun.conf` | Mac Mini `/etc/ssh/sshd_config.d/50-dwh-rerun.conf` | 公開鍵のみ・ForceCommand・転送や TTY の禁止 |
| `authorized_keys.example` | Mac Mini `/etc/ssh/authorized_keys/dwhrerun`（root 644） | `from=` で tailnet のアドレスだけに絞る |
| `jobs.conf.example` | Mac Mini `/etc/dwh-rerun/jobs.conf`（root 644） | 再実行してよいユニットの一覧。root 所有でないと helper が断る |
| `rerun_client.py` | GitHub のランナー | 起動完了を待ち、ジョブを順に start → 終わりを待つ → ログ末尾を出す |

テストは `transform/tests/test_rerun.py`（模擬の systemd・SSH で動く。ゲートは dash と bash の両方で確かめる）。

## Mac Mini 側の準備（Ubuntu 24.04）

管理者ユーザーで、`/home/ikuty/finance-dwh` をこのブランチがマージされた `main` にしてから、
`ops/rerun/` で実行する。

```bash
# 1. ユーザーとスクリプト
sudo useradd --system --shell /bin/sh --home-dir /var/lib/dwhrerun --no-create-home dwhrerun
sudo install -o root -g root -m 755 dwh_rerun_helper.py /usr/local/bin/dwh-rerun-helper
sudo install -o root -g root -m 755 dwh-rerun-gate /usr/local/bin/dwh-rerun-gate

# 2. 再実行してよいユニットの一覧
sudo install -d -o root -g root -m 755 /etc/dwh-rerun
sudo install -o root -g root -m 644 jobs.conf.example /etc/dwh-rerun/jobs.conf

# 3. sudo と sshd
sudo visudo -cf sudoers-dwh-rerun && sudo install -m 440 sudoers-dwh-rerun /etc/sudoers.d/dwh-rerun
sudo install -m 644 sshd-dwh-rerun.conf /etc/ssh/sshd_config.d/50-dwh-rerun.conf
sudo install -d -m 755 /etc/ssh/authorized_keys

# 4. 鍵を作る（Mac Mini 上で作り、秘密鍵は GitHub Secrets に入れたら消す）
ssh-keygen -t ed25519 -N '' -C finance-dwh-rerun -f /tmp/dwh-rerun-key
echo "restrict,from=\"100.64.0.0/10,fd7a:115c:a1e0::/48\" $(cat /tmp/dwh-rerun-key.pub)" \
  | sudo tee /etc/ssh/authorized_keys/dwhrerun >/dev/null
sudo chmod 644 /etc/ssh/authorized_keys/dwhrerun
sudo sshd -t && sudo systemctl reload ssh

# 5. 確かめる（読むだけ。ジョブは動かさない）
sudo -l -U dwhrerun                                     # /usr/local/bin/dwh-rerun-helper の1行だけ
sudo /usr/local/bin/dwh-rerun-helper status transform   # ActiveState=... が並ぶ
sudo /usr/local/bin/dwh-rerun-helper ready              # running（または degraded）
```

## GitHub 側の準備

リポジトリの Settings → Secrets and variables → Actions に2つ足す（ほかは deploy と共用）。

| Secret | 値 |
|---|---|
| `RERUN_SSH_PRIVATE_KEY` | Mac Mini の `/tmp/dwh-rerun-key` の中身（登録したら `rm /tmp/dwh-rerun-key*`） |
| `MAC_MINI_KNOWN_HOSTS` | Mac Mini で `echo "<MAC_MINI_HOST の値> $(cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub)"` の出力1行 |

`MAC_MINI_HOST` は deploy で使っている Secret と同じ値（Tailscale のホスト名）。Tailscale のアクセス制御は
deploy と同じ（`tag:ci` → Mac Mini の 22番）で足りる。

## 使い方

Actions → `finance-dwh - Rerun daily jobs` → Run workflow で `target` を選ぶ。

| target | 動くもの |
|---|---|
| `daily` | transform（landing 取り込み → dbt build → レポート → Slack 通知）→ 成功したら mart-transfer |
| `transform` | transform だけ |
| `mart-transfer` | mart-transfer だけ |

Claude Duet から（Mac Mini が止まっていれば、先に finance-tools の power で up する）:

```bash
gh api -X POST repos/ikuty/finance-tools/actions/workflows/power.yml/dispatches -f ref=main -f 'inputs[action]=up'
gh api -X POST repos/ikuty/finance-dwh/actions/workflows/finance-dwh-rerun.yml/dispatches \
  -f ref=main -f 'inputs[target]=daily'
# 結果
gh api 'repos/ikuty/finance-dwh/actions/workflows/finance-dwh-rerun.yml/runs?per_page=1' \
  --jq '.workflow_runs[0] | {id, status, conclusion}'
```

power の up は2時間のリースを取るので、その間は他からの down が断られる。

## 実機で確かめること

- Mac Mini 側の準備の 5 が期待どおりになる
- `target=mart-transfer` で1回動かし、緑になる
- `daily` で transform の後に mart-transfer が動き、Slack 通知が来る
- `log_lines` を使う前に、Mac Mini で `journalctl -u finance-dwh-transform.service -n 200` を見て、秘密情報（AWS の鍵・Webhook URL）が出ていないこと
