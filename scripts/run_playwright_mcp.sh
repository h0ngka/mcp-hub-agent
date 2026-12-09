#!/usr/bin/env bash
# library 서버(광명시도서관 예약)용 Playwright MCP를 로컬에서 띄운다.
# Hub는 이 프로세스를 직접 띄우지 않는다(Ollama와 같은 취급). 자세한 설명은 docs/DEVELOPMENT.md.
#
#   --port 8931 --host 127.0.0.1  Streamable HTTP 엔드포인트 http://127.0.0.1:8931/mcp (PLAYWRIGHT_MCP_URL)
#   --headless                    창 없이 실행. 디버깅할 때만 이 옵션을 빼고 띄운다
#   --isolated                    브라우저 프로필을 메모리에만 둔다. MCP 세션(=Hub 요청 하나)마다 깨끗한 컨텍스트
#   --allowed-origins             브라우저 요청을 도서관 사이트로 제한한다(보안 경계는 아님, 리다이렉트는 막지 않음)
#                                 로그인 뒤 사이트가 http://gmlib.gm.go.kr/ 로 보내는 요청도 막힌다(chrome-error 화면).
#                                 세션 쿠키가 평문으로 나가지 않게 일부러 http 출처는 넣지 않는다(servers.yaml 안내가 이를 성공으로 본다)
#   --no-webmcp                   페이지가 등록하는 WebMCP 도구를 노출하지 않는다
#   --image-responses omit        스크린샷 이미지를 응답에 넣지 않는다(Qwen은 텍스트 스냅샷만 씀)
#   --output-dir                  동작마다 남기는 스냅샷(.yml)·콘솔 로그 위치. 저장소 밖에 둔다(기본: 작업 폴더의 .playwright-mcp)
#
# 비밀값은 Playwright MCP의 --secrets 대신 Hub의 {{GMLIB_ID}}/{{GMLIB_PW}} 자리표시자 주입을 쓴다.
# 버전은 고정한다. 올릴 때는 --help와 tools/list로 옵션·도구 이름을 다시 확인한다.
set -euo pipefail

PORT="${PLAYWRIGHT_MCP_PORT:-8931}"
OUTPUT_DIR="${PLAYWRIGHT_MCP_OUTPUT_DIR:-${TMPDIR:-/tmp}/playwright-mcp-output}"
mkdir -p "$OUTPUT_DIR"
cd "$OUTPUT_DIR"

exec npx -y @playwright/mcp@0.0.86 \
  --port "$PORT" --host 127.0.0.1 \
  --headless --isolated \
  --allowed-origins "https://gmlib.gm.go.kr" \
  --no-webmcp \
  --image-responses omit \
  --output-dir "$OUTPUT_DIR"
