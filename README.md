# binding-linux

SteamVR の「バインディング登録」と「バインディング実行」を、SteamVR の外
（WiVRn / Monado + xrizer など）でも使えるようにするための小さな常駐ブリッジです。

```
WayVR / スクリプト / キーバインド
  └─ binding-linux "VRChat:mic"        (短命 CLI)
       │ Unix socket (JSON)
       ▼
  binding-linux daemon
       │ 抽象 Unix socket
       ▼
  OpenXR レイヤー (ゲームプロセス内)
       └─ xrGetActionStateBoolean / Float / Vector2f を上書き
```

- ゲーム側の `actions.json` / バインディングファイルは変更しません。
- 物理コントローラの入力を偽装するのではなく、**ゲームが最終的に読むアクション状態**を注入します。
- 1 回デーモンを起動すれば、あとは `binding-linux "App:Command"` を呼ぶだけです。
- VRChat は最初から使えるプリセット付き。他の OpenVR / OpenXR ゲームも
  `binding-linux list <App>` でアクションを列挙して同じように使えます。

> **注意**: これは SteamVR のバインディングエンジンそのものを再実装するものでは
> ありません。ゲームが読むアクションを直接 ON/OFF するため、チョードや
> 「長押しで別アクション」といった入力側のロジックは通りません。ゲーム側の
> 最終操作を発火させる用途向けです。

---

## 必要なもの

- Linux x86_64
- Python 3.11 以上（デーモン / CLI。追加パッケージ不要）
- CMake / C コンパイラ（OpenXR レイヤーのビルド用）
- OpenXR ヘッダ（Arch なら `openxr` パッケージ）
- WiVRn + xrizer（OpenVR ゲームを OpenXR に変換する構成）

OpenXR レイヤーはゲームプロセス内で動きます。SteamVR ネイティブの OpenVR
ゲーム（xrizer を通さないもの）は対象外です。

---

## ビルドとインストール

```sh
cd binding-linux

# 1. OpenXR レイヤーをビルド
make layer

# 2. CLI を ~/.local/bin に置く
mkdir -p ~/.local/bin
ln -sf "$PWD/binding-linux" ~/.local/bin/binding-linux

# 3. レイヤーをユーザー領域にインストール
binding-linux install-layer

# 4. 設定ファイル（任意）
binding-linux init
```

`install-layer` は次の 2 ファイルを
`~/.local/share/openxr/1/api_layers/implicit.d/` に置きます。

- `binding_linux.json`（OpenXR レイヤーマニフェスト）
- `libbinding_linux_layer.so`

暗黙レイヤーなので、対応する OpenXR アプリを起動するだけで読み込まれます。
ゲームの起動オプション変更は不要です。

システム全体に入れる場合:

```sh
sudo binding-linux install-layer --system
```

Steam / Proton の pressure vessel 内から `~/.local/share` が見えない場合は、
後述の「レイヤーが読み込まれない」を参照してください。

---

## 起動

### 手動

```sh
binding-linux daemon -v
```

別ターミナルから:

```sh
binding-linux status
binding-linux list VRChat
binding-linux "VRChat:mic"
```

### systemd user service（おすすめ）

```sh
# ユーザー unit は ~/.local/share/systemd/user にも置けます。
# ~/.config/systemd/user でも同じように動きます。
mkdir -p ~/.local/share/systemd/user
cp systemd/binding-linux.service ~/.local/share/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now binding-linux

systemctl --user status binding-linux
journalctl --user -u binding-linux -f
```

設定変更後:

```sh
binding-linux reload
# または
systemctl --user reload binding-linux
```

停止・再起動:

```sh
systemctl --user stop binding-linux
systemctl --user restart binding-linux
```

---

## 使い方

### 基本

```sh
binding-linux "VRChat:mic"
binding-linux "VRChat:action_menu"
binding-linux "VRChat:quick_menu"
binding-linux "VRChat:personal_mirror"
binding-linux "VRChat:camera"
binding-linux "VRChat:gesture_toggle"
binding-linux "VRChat:jump"
```

`binding-linux "App:Command"` は `binding-linux trigger "App:Command"` と同じです。

### アクション一覧

```sh
binding-linux list VRChat
binding-linux list VRChat --set global
binding-linux list VRChat --json
```

レイヤーがゲーム内で `xrCreateAction` したアクションがそのまま出ます。
VRChat の場合は `mic`, `action_menu`, `personal_mirror`, `camera`,
`gesture_toggle` などが `global` セットに並びます。

### 手動指定

自動解決で足りない場合は `set/action` 形式で直接指定できます。

```sh
binding-linux "VRChat:global/mic"
binding-linux "VRChat:personal_mirror"
binding-linux "VRChat:menu/confirm"
binding-linux "VRChat:action_menu/select"
binding-linux "VRChat:drone/take_picture"
```

### 押し方の指定

```sh
# 押して離す（デフォルト 150ms）
binding-linux "VRChat:mic"

# 長押し
binding-linux trigger "VRChat:menu" --kind hold --ms 700

# VRChat の「押すたびに切り替わる」アクションは press でOK
binding-linux "VRChat:personal_mirror"

# デーモン側で押しっぱなし状態を保持する toggle（grab の保持など）
binding-linux trigger "VRChat:grab" --kind toggle --hand right

# 直接値をセット（ベクトルは X,Y）
binding-linux trigger "VRChat:move" --value 0,1 --ms 1000
binding-linux trigger "VRChat:rotate" --value 1,0 --ms 500

# 左右を指定
binding-linux trigger "VRChat:grab" --hand right --ms 500

# 明示的に離す
binding-linux trigger "VRChat:grab" --kind clear --hand right
```

`press` / `hold` / `toggle` は boolean アクション向けです。
float / vector2 アクションは `--value` を付けます。

> VRChat のマイク・ミラー・カメラなどは、ゲーム側が「押した瞬間」で
> トグルします。設定では `type = "press"` を使ってください。
> `type = "toggle"` は、デーモンが true のまま保持して次の呼び出しで
> false にしたい場合（grab の保持など）用です。

### WayVR から

`examples/wayvr-panel.xml` を参考にしてください。`::ShellExec` で
`~/.local/bin/binding-linux` を呼ぶだけです。

```xml
<Button _press='::ShellExec $HOME/.local/bin/binding-linux "VRChat:mic"'>
  <label text="Mic" />
</Button>
```

リポジトリのパスにスペースが含まれる場合は、`~/.local/bin` の
シンボリックリンク経由で呼んでください。

---

## VRChat の例

| コマンド | 内容 |
|---|---|
| `VRChat:mic` | マイク ON/OFF |
| `VRChat:action_menu` | Action Menu を開く |
| `VRChat:quick_menu` | Quick Menu を開く |
| `VRChat:main_menu` | Main Menu を開く |
| `VRChat:personal_mirror` | Personal Mirror |
| `VRChat:personal_mirror_lock` | Personal Mirror の grabbing |
| `VRChat:face_mirror` | Face Mirror |
| `VRChat:camera` | カメラ |
| `VRChat:stream_camera` | Stream Camera |
| `VRChat:earmuffs` | Earmuffs |
| `VRChat:gesture_toggle` | ジェスチャー ON/OFF |
| `VRChat:hud` | HUD |
| `VRChat:nameplates` | Nameplate モード切替 |
| `VRChat:chatbox` | Chatbox を開く |
| `VRChat:safe_mode` | Safe Mode |
| `VRChat:jump` | ジャンプ |
| `VRChat:interact` | Interact |
| `VRChat:grab` | Grab |
| `VRChat:drop` | Drop |
| `VRChat:moveforward` | 前進（1 秒） |
| `VRChat:turnleft` | 左旋回 |

メニュー内の操作は、対応する Action Set が有効なときだけゲームが読みます。
`menu/confirm` などは Quick Menu を開いてから、`action_menu/select` は
Action Menu を開いてから使ってください。

---

## 設定ファイル

`~/.config/binding-linux/config.toml`

```toml
[daemon]
socket = "$XDG_RUNTIME_DIR/binding-linux.sock"
layer_socket = "binding-linux-layer"
pulse_ms = 150
#default_app = "VRChat"

[apps.VRChat]
match = ["VRChat"]
preset = "vrchat"

[apps.VRChat.commands.speak]
action = "global/mic"
type = "press"
description = "Toggle microphone"

[apps.MyGame]
match = ["MyGame"]
```

- `match` は xrizer / OpenXR が報告するアプリ名に対する部分一致です。
- `preset = "vrchat"` で VRChat の組み込みエイリアスが有効になります。
- `commands.<name>` は `binding-linux "VRChat:<name>"` のエイリアスです。
- `action` は `set/action` 形式です。

他のゲームは、まず `binding-linux list <App>` でアクションを確認し、
必要なら `commands` にエイリアスを追加してください。

---

## 仕組み

1. OpenXR レイヤーがゲーム内の `xrCreateActionSet` / `xrCreateAction` をフックし、
   アクション名・型・左右 subaction をデーモンに登録します。
2. デーモンは `binding-linux "VRChat:mic"` を受け取り、アクションを解決します。
3. レイヤーに `SET` を送り、`xrGetActionStateBoolean` などの戻り値を上書きします。
4. パルス終了時に `SET false` を送り、次の sync で物理入力に戻します。

`changedSinceLastSync` もレイヤー側で管理しているので、
`GetStateDown` 系の「押した瞬間」もゲームに伝わります。

---

## トラブルシューティング

### VRChat が `list` に出ない

1. デーモンが動いているか:
   ```sh
   binding-linux status
   binding-linux doctor
   ```
2. レイヤーがインストールされているか:
   ```sh
   ls ~/.local/share/openxr/1/api_layers/implicit.d/
   ```
3. `BINDING_LINUX_DISABLE` が設定されていないか:
   ```sh
   env | grep BINDING_LINUX
   ```
4. xrizer のログを確認:
   ```sh
   tail -f ~/.local/state/xrizer/xrizer.txt
   ```
   `Num layers available` に `XR_APILAYER_binding_linux` が出ていれば
   レイヤーは読み込まれています。
5. ゲームを再起動してください。レイヤーは OpenXR インスタンス作成時に
   読み込まれるため、インストール前から起動しているゲームには入りません。

### Steam / Proton でレイヤーが見えない

pressure vessel 内から `~/.local/share` が見えない場合があります。
Steam の起動オプションで明示してください。

```text
XR_API_LAYER_PATH=%h/.local/share/openxr/1/api_layers/implicit.d XR_ENABLE_API_LAYERS=XR_APILAYER_binding_linux %command%
```

`%h` が展開されない場合は絶対パスで指定してください。
WiVRn ダッシュボードから起動している場合は、ダッシュボード側の環境変数に
同じ値を設定するか、ゲームディレクトリ内にレイヤーを置いて
`XR_API_LAYER_PATH` をそのディレクトリに向けてください。

### レイヤーは出るがアクションが反応しない

- `binding-linux list VRChat` に目的のアクションがあるか確認。
- `binding-linux "VRChat:global/mic"` のように `set/action` で直接指定。
- 左右指定が必要なアクションは `--hand left` / `--hand right` を試す。
- メニュー系は対応するメニューを開いてから実行する。
- デーモンを `-v` で起動し、`trigger ... kind=press` が出ているか確認。

### アクション名がわからない

```sh
binding-linux list VRChat --json | jq '.apps[0].actions[] | {set,name,type}'
```

`name` がレイヤーが報告した名前です。`localized` はゲームの
`actions.json` のローカライズ名ですが、xrizer の版によっては
アクション名と同じになることがあります。

---

## 制限

- **WiVRn / Monado + xrizer など、OpenXR に変換されるゲームが対象**です。
  SteamVR ネイティブの OpenVR ゲームは対象外です。
- 物理入力の完全な再現ではありません。最終アクションを直接発火します。
- Action Set が無効な間は、ゲームがそのアクションを読まないことがあります。
- ポーズ / スケルトン / ハプティクスは注入しません（boolean / float / vector2 のみ）。
- ゲームによっては `IVRInput` を直接使わず、レガシー入力を使う場合があります。
  その場合はアクションが見えません。

### EAC / 利用規約について

VRChat は Easy Anti-Cheat を導入しています。このツールはゲームファイルを
変更せず、OpenXR の入力レイヤーとしてアクション状態を注入するだけですが、
「非公式な入力注入」とみなされる可能性はゼロではありません。
OSC など公式の入力 API で足りる操作は、そちらを使うのが安全です。
xrBinder など OpenXR レイヤーを使う既存ツールの前例はありますが、
自己責任で使用してください。

---

## セキュリティ

- CLI ソケットは `$XDG_RUNTIME_DIR` 以下、`0600`。
- レイヤーとの通信用ソケットは Linux の抽象 Unix ソケット（同一ユーザーのみ）。
- ネットワークには何も公開しません。
- レイヤーは `BINDING_LINUX_DISABLE=1` で無効化できます。

---

## ファイル構成

```
binding-linux
├── binding-linux                 # ランチャー
├── config.example.toml
├── examples/wayvr-panel.xml
├── layer/
│   ├── CMakeLists.txt
│   ├── manifest.json
│   └── src/layer.c               # OpenXR レイヤー
├── src/binding_linux/
│   ├── actions.py                # アクション解決
│   ├── cli.py
│   ├── config.py
│   ├── daemon.py
│   ├── layer_protocol.py
│   ├── protocol.py
│   └── vrchat.py                 # VRChat プリセット
├── systemd/binding-linux.service
└── tests/
```

テスト:

```sh
make test
```

---

## ライセンス

GPL 3.0
