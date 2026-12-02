{ pkgs }:
let
  inherit (pkgs) lib;
  columns = pkgs.fetchFromGitHub {
    owner = "elied-dev";
    repo = "herdr-agent-columns";
    rev = "376da6301221bef23dc88027140005e62c2919bb";
    hash = "sha256-5+akuLBloDhyCybQxJaBZrL/RYYjnvZJlv+DO+9cgH4=";
  };
  sidebar = pkgs.fetchFromGitHub {
    owner = "Lakris2407";
    repo = "herdr-mods";
    rev = "2e0fa6baedff933df5088db0be0e97cb1b6cd9e3";
    hash = "sha256-B6vBmgKYkgU2K2ef+N+Uwbn26oYemY0xK5isAY+Esf4=";
  };
  viewer = pkgs.rustPlatform.buildRustPackage {
    pname = "herdr-agents-graph";
    version = "0.4.0";
    src = pkgs.fetchFromGitHub {
      owner = "m16khb-org";
      repo = "herdr-agents-graph";
      rev = "bf3a2116b3fab2fda68d6c4e1e4a5cb6c71b74b4";
      hash = "sha256-T+qm5nz3FOBr3glFjrDkuTAGqaa5DpVXVWUlPIwVAZ4=";
    };
    cargoHash = "sha256-UYo/h+DjF0L/jewdKtHKlTG0LTdoUGzUxqz3v7dqorI=";
    # Upstream dates a session fixture by its mtime; store files start in 1970.
    preCheck = ''
      find assets -type f -exec touch {} +
    '';
    postInstall = ''
      install -Dm644 -t "$out/share/licenses/agents-graph" LICENSE NOTICE
      install -Dm644 design/seed/LICENSE "$out/share/licenses/agents-graph/LICENSE-APACHE-SEED"
      install -Dm644 design/seed/NOTICE "$out/share/licenses/agents-graph/NOTICE-SEED"
    '';
    meta.mainProgram = "agents-graph";
  };
  layout = "herdr-lab";
  workspace =
    pkgs.runCommand "herdr-lab-workspace"
      {
        nativeBuildInputs = [
          pkgs.nodejs
          pkgs.jq
          pkgs.patch
        ];
      }
      ''
        app="$out/share/herdr-app"
        mkdir -p "$app/layouts" "$app/mods"
        jq '
          .colors.idle = "#94a3b8" |
          del(.font_size) |
          (.children[] | select(.id == "sidebar")) |= (
            .size = {weight: 1} | del(.min, .max) |
            (.children[] | select(.id == "sidebar-lists").children) |= (
              map(if .id == "agents" then .content.mod = "agents-plus" | .size = {weight: 2} else . end) +
              [{id: "helpers", type: "block", size: {weight: 3}, content: {mod: "agent-helpers"}}]
            )
          ) |
          (.children[] | select(.id == "work")) |= (
            .size = {weight: 4} |
            (.children[] | select(.id == "cols-cards").size) = {weight: 2} |
            (.children[] | select(.id == "workspace").size) = {weight: 3}
          ) |
          walk(if type == "object" and .mod? == "agent-columns-chrome" then .mod = "workspace-chrome" else . end)
        ' ${columns}/layouts/agent-columns.json > "$app/layouts/${layout}.json"
        cp ${columns}/layouts/agent-columns.svg "$app/layouts/"
        cp -r ${columns}/mods/{agent-columns,agent-columns-spaces} ${sidebar}/agents/mods/agents-plus "$app/mods/"
        chmod -R u+w "$app/mods"
        patch -d "$app/mods" -p1 < ${../files/config/herdr-lab/agent-columns.patch}
        patch -d "$app/mods" -p1 < ${../files/config/herdr-lab/agents-plus.patch}
        for mod in agent-columns agents-plus; do
          cp ${../files/config/herdr-lab/ownership.js} "$app/mods/$mod/ownership.js"
        done

        helpers=${../files/config/herdr-lab/agent-helpers}
        install -Dm644 -t "$app/mods/agent-helpers" $helpers/mod.json $helpers/parse.js
        substitute $helpers/main.js "$app/mods/agent-helpers/main.js" \
          --replace-fail '@agentsGraph@' '${lib.getExe viewer}'
        printf '%s\n' '{"layout":"${layout}","frame.welcomed":"finished"}' > "$app/shared.json"

        cp -r ${viewer.src}/assets fixtures
        chmod -R u+w fixtures
        find fixtures -type f -exec touch {} +
        (cd fixtures && ${lib.getExe viewer} inspect claude/demo.jsonl) > claude.txt
        ${lib.getExe viewer} inspect "$(ls fixtures/codex/cli-0.153.4/2026/09/07/*.jsonl | sort | head -n 1)" > codex.txt
        node $helpers/parse.test.mjs claude.txt codex.txt
        node ${../files/config/herdr-lab}/ownership.test.mjs

        install -Dm644 ${columns}/LICENSE "$out/share/licenses/agent-columns/LICENSE"
        install -Dm644 ${sidebar}/agents/LICENSE "$out/share/licenses/agents-plus/LICENSE"
      '';
in
{
  inherit workspace viewer layout;
}
