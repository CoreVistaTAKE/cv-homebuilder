# PageFlowAI Wave39 外部HTTPS staging受入

## 目的

PageFlowAI stagingから、production Customer Coreを使わず、隔離したCustomer Core Wave36へ外部HTTPSで署名受付できることを一回限り確認する。

Cloudflare Quick Tunnelは公式上、開発・試験専用であり、恒常stagingやproductionの代替にはしない。

## 変更しない対象

- `cv-homebuilder` production
- `corevista-customer-core` production
- 実顧客data
- 実メール、決済、契約、資格情報、公開
- 他製品のHeroku app

## 変更する対象

- `cv-homebuilder-stg`だけ
- exact PageFlowAI commit `4f3e9fa44ee9c444c2b65a48fe8cae38a183503e`
- Wave39用6設定（試験中だけ）
- staging PostgreSQLの合成受付証跡

## 安全境界

1. Customer Coreは`127.0.0.1`だけにbindする。
2. Cloudflare Quick Tunnelはrandom `*.trycloudflare.com`で短時間だけ開く。
3. Customer Core wrapperはAI、Stripe、mail、Graph、LINE、Telegram等の外部credentialをimport前に削除する。
4. 受付はcapture-onlyで、顧客、契約、決済、顧客資格情報、mail、公開を開始しない。
5. Heroku secretはprocess memoryとHTTPS APIだけで扱い、CLI引数、log、receiptへ保存しない。
6. 試験終了時は成功・失敗に関係なく6設定を削除し、tunnelとlocal receiverを停止する。
7. 失敗時はstaging codeを開始前releaseへrollbackする。
8. production releaseが変わった場合はPASSにしない。

## 実行条件

- Cloudflare利用条件への代表者承認
- boundedなstaging変更への代表者承認
- owner-approved `cloudflared.exe`
- Wave39 worktree clean
- Wave39用6設定がstagingで0件
- production/staging web dynoがup
- Heroku remoteが`cv-homebuilder-stg`と完全一致

## Dry-run

```powershell
.\Run-PageFlowExternalHTTPSStagingAcceptance.ps1
```

Dry-runはHeroku、Cloudflare、productionを変更しない。

## 承認後の実行形

```powershell
.\Run-PageFlowExternalHTTPSStagingAcceptance.ps1 `
  -Execute `
  -OwnerApprovedCloudflareTerms `
  -OwnerApprovedStagingMutation `
  -CloudflaredExe 'C:\approved\cloudflared.exe'
```

`cloudflared.exe`の取得・利用条件承認は、runner自身では行わない。

## PASS条件

- external PageFlowAI challenge/application/replay/conflict
- temporary HTTPS receiverで署名受付
- 未署名receiver request拒否
- wrong worker token拒否
- Customer Core初回password変更
- Customer Core operator readback
- Customer Core副作用7 table不変
- PageFlowAI outbox delivered/payload最小化
- PostgreSQL SSL
- PC/mobile UI
- 終了後6設定0件、local listener 0、production release不変

## PASS後も残るもの

- 恒常Customer Core staging
- 常時monitoring/alert
- 正式な法務・販売運用決裁
- 決済、mail、導入、継続課金、解約
- production transport P0解消とproduction受入

