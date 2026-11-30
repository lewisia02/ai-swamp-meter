# 観点A：Anthropicの推奨する形になっているか

Claude Codeの仕組み（Skill・サブエージェント・Hook・CLAUDE.md・settings・ヘッドレス実行）と、エージェント設計が、Anthropicの公式ドキュメント・公式の技術記事の推奨に沿っているかを見る。

## 最初に必ず守ること

- **公式ドキュメントは、レビューのたびにWebFetchで直接取得して確かめる。** Claude Codeは頻繁に更新され、使えるフィールドや推奨が変わる。本ファイルの「確認済みの事実」は、確かめる起点であって正本ではない。
- **要約を鵜呑みにしない。** サブエージェント（`claude-code-guide`等）に調べさせた要約は、判定に使う前に、少なくとも「存在する／しない」「上限値」「意味（制限か事前承認か等）」の主張を、原文を取得して1件ずつ確かめる。要約は、存在するフィールドを「存在しない」とし、根拠の無い数値基準（文字数の目安等）を作ることがある。
- 公式に書かれていないことを「推奨」として扱わない。公式に根拠が無い観点は、観点B（ソフトウェア工学の知見）か観点D（仕組みとしての品質）として扱う。
- 取得したURLと取得日を報告書に書く。

## 取得する公式ドキュメント（起点）

URLが移動している場合は、WebSearchで同じ題名の最新のページを探す。

| 対象 | URL |
|---|---|
| Skill | https://code.claude.com/docs/en/skills.md |
| サブエージェント | https://code.claude.com/docs/en/sub-agents.md |
| Hook | https://code.claude.com/docs/en/hooks.md |
| CLAUDE.md・rules・memory | https://code.claude.com/docs/en/memory.md |
| 権限・パーミッションモード | https://code.claude.com/docs/en/permissions.md 、https://code.claude.com/docs/en/permission-modes.md |
| settings | https://code.claude.com/docs/en/settings-reference.md |
| ヘッドレス実行（`claude -p`） | https://code.claude.com/docs/en/headless.md |
| Claude Codeのベストプラクティス | https://code.claude.com/docs/en/best-practices.md |
| Agent Skillsの書き方のベストプラクティス | Anthropicのドキュメント内の「Skill authoring best practices」（WebSearchで最新の場所を探す） |
| エージェント設計 | https://www.anthropic.com/engineering/building-effective-agents 、同じエンジニアリングブログのコンテキスト設計（context engineering）に関する記事 |

## 確認済みの事実（2026-09-25時点。起点として使い、レビューのたびに原文で確かめ直す）

- **SKILL.mdのfrontmatter**：`name`、`description`（推奨）、`when_to_use`、`argument-hint`、`arguments`、`disable-model-invocation`、`user-invocable`、`allowed-tools`、`disallowed-tools`、`model`、`effort`、`context`（`fork`）、`agent`（`context: fork`のときのサブエージェントの種類）、`background`、`hooks`、`paths`、`shell`、`metadata`、`license`、`compatibility`がある（skills.md）。
- `description`と`when_to_use`は合わせて1,536文字でSkill一覧から切り詰められる。SKILL.mdは500行未満に保ち、詳しい参照資料は別ファイルへ移す（skills.md）。
- **`allowed-tools`は事前承認であり、制限ではない。** 起動した回の応答の間だけ有効で、次のメッセージで消える。記載していないツールも呼べる（権限設定に従う）。ツールを使わせたくない場合は`disallowed-tools`を使う（skills.md）。
- **サブエージェントのfrontmatter**：`name`（必須）、`description`（必須）、`tools`、`disallowedTools`、`model`、`permissionMode`、`maxTurns`、`skills`、`mcpServers`、`hooks`、`memory`、`background`、`omitClaudeMd`、`effort`、`isolation`、`color`、`initialPrompt`、`experimental`がある（sub-agents.md）。
- `permissionMode: bypassPermissions`のサブエージェントは、メインの会話がそのモードのときだけそのモードで動く（sub-agents.md）。
- `skills`はSkillの本文全体をサブエージェントの起動時に読み込む。読み込む対象を決めるだけで、他のSkillを使えなくするものではない。`disable-model-invocation: true`のSkillは読み込めない（sub-agents.md）。
- サブエージェントのdescriptionは委任の判断に使われ、コンテキストを消費するため短く保つ。組み込み以外の合計が15,000トークンを超えると起動時に警告される（sub-agents.md）。

## 確かめる項目

| # | 項目 | 確かめ方 |
|---|---|---|
| A-1 | **frontmatterのフィールドが、公式に存在し、意図どおりの意味で使われているか** | Skill・エージェントのfrontmatterのキーを全件抜き出し、取得した公式の一覧と突き合わせる。存在しないキー、意味の取り違え（`allowed-tools`を制限と思って書いている等）を指摘する |
| A-2 | **descriptionが「何をするか」と「いつ使うか」を示しているか** | 自動で起動されるべきSkill・委任されるべきエージェントは、descriptionだけで使う場面を判断できるか。手動起動に限るものは`disable-model-invocation: true`か |
| A-3 | **本文の長さと、段階的な読み込み（progressive disclosure）** | SKILL.mdの行数。500行に近いもの、特定の場面でしか要らない詳細が本文にあるものは、参照ファイルへの分離を検討する。参照ファイルが深い入れ子になっていないか |
| A-4 | **副作用のある手順の起動の仕方** | コミット・承認の記録・外部への送信など副作用のある手順が、モデルの判断で自動起動されないようになっているか |
| A-5 | **権限の最小化** | エージェントの`tools`、Skillの`allowed-tools`、`permissionMode`、settingsの`permissions`が、役割に必要な範囲か。`bypassPermissions`を使う場合、その代わりに何で安全を守っているか（Hook等）が示されているか |
| A-6 | **Hookの作り方** | 入力（`tool_input`の形）の扱い、拒否の返し方（終了コード・JSON出力）、失敗したときに通すか止めるか、実行時間。公式のHookのドキュメントと突き合わせる |
| A-7 | **CLAUDE.mdの書き方** | 常に読み込まれる内容として適切か（具体的な規則か、コードから読める情報・一般論・頻繁に変わる情報を書いていないか、分量）。特定の作業でしか要らない規則は、`rules/`（`paths`で条件付き）やSkillへ移せないか |
| A-8 | **ヘッドレス実行の使い方** | `claude -p`の呼び出し方（出力形式、権限の渡し方、読み込まれる設定）が、公式の推奨と用途に合っているか |
| A-9 | **エージェント設計の原則** | 単純なワークフローで足りる箇所にエージェントを使っていないか。エージェントの役割が1つに絞られているか。エージェントに渡すツール・入力の説明が明確か。判断の過程が記録されて追えるか（building-effective-agents等） |
| A-10 | **コンテキストの設計** | エージェントに渡す入力が、必要十分に絞られているか（渡しすぎ・不足）。長い作業で、記録を外部（ファイル・Ledger等）に残して引き継いでいるか |
