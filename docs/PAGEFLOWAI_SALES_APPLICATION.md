# PageFlowAI 導入相談・Customer Core連携

## 目的

PageFlowAIを導入したい会社・施設の相談を、公開ブラウザからPageFlowAIサーバーへ送り、サーバー側で署名してCustomer Coreのcapture-only受付へ渡す。

PageFlowAIが顧客向けに生成するサイトの問い合わせフォームとは別機能である。生成サイトの応募・見学・施設問い合わせを、CoreVista-Japanの製品販売申込へ送ってはならない。

## 公開経路

- 画面: `GET /pageflowai/apply`
- challenge: `GET /api/public/pageflowai/application-challenge`
- browser受付: `POST /api/public/pageflowai/applications`
- outbox worker: `POST /api/internal/pageflowai/application-outbox/drain`
- Customer Core: `POST /api/integrations/pageflowai/public-intake`

ログイン画面の「導入相談（契約・課金は開始しません）」から公開画面へ進む。

## 必須設定

秘密値そのものは文書、画面、ログ、Gitへ保存しない。

| 設定 | 用途 |
|---|---|
| `PAGEFLOWAI_PUBLIC_FORM_CHALLENGE_SECRET` | browser challenge、fingerprint、rate-limit識別子をHMAC化する32文字以上の専用secret |
| `PAGEFLOWAI_CUSTOMER_CORE_INTAKE_DELIVERY_ENABLED` | `1`の時だけCustomer Coreへの送信を許可 |
| `PAGEFLOWAI_CUSTOMER_CORE_INTAKE_URL` | HTTPSのPageFlowAI専用Customer Core受付URL |
| `PAGEFLOWAI_CUSTOMER_CORE_INTAKE_SECRET` | Customer Core側のPageFlowAI専用secretと一致する32文字以上の値 |
| `PAGEFLOWAI_CUSTOMER_CORE_ALLOWED_HOSTS` | 許可するCustomer Core hostをカンマ区切りで固定 |
| `PAGEFLOWAI_INTAKE_WORKER_TOKEN` | outbox worker専用の32文字以上のtoken |

法務URLは必要に応じて `PAGEFLOWAI_TERMS_URL`、`PAGEFLOWAI_PRIVACY_URL`、`PAGEFLOWAI_COMMERCE_URL` で設定する。HTTPS以外は拒否する。

## 安全境界

- Customer Core署名secretをブラウザへ渡さない。
- challengeは接続fingerprintと有効時間へ結び付ける。
- honeypot、同一origin、本文16KiB上限、IP/メールhash別rate limitを適用する。
- 相談本文に氏名追加、病歴、診断名、連絡先、認証情報、決済情報を入力させない。
- 同じchallengeは同じ申込番号となる。再送照合は、初回の正確な同意時刻とは別に、入力内容・6確認・法務版だけの安定hashで行い、同内容は冪等、内容変更は競合拒否する。
- 申込を受けても顧客、契約、請求、決済、資格情報、メール、公開を開始しない。
- Customer Core受領後はPageFlowAI側のpayload本文を消去し、hash、同意hash、受付番号だけを残す。
- 未送信payloadは90日でexpiredとし、worker実行時に本文を消去する。
- 送信失敗は指数バックオフで最大8回。8回目で`manual_review`となり自動再送を止める。

## 受入順序

1. productionと分離したPageFlowAI staging、Customer Core stagingを用意する。
2. 両側に製品専用secretと許可hostを設定する。値は出力しない。
3. 合成データだけで画面→outbox→署名→Customer Core→operator readbackを通す。
4. Customer Coreの顧客・契約・決済・メール・資格情報・公開が不変であることを確認する。
5. PageFlowAI outbox本文消去、dump、別DB restore、再送、8回上限、expired処理を確認する。
6. 法務版、価格、返金・解約、メール、決済を別gateで受け入れる。
7. 代表者承認後だけ本番へ昇格する。

現時点では本番配備、実申込、実メール、実決済を行わない。
