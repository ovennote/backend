#!/usr/bin/env bash
# OVENOTE 서버 배포 (OVENOTE-152)
#
# backend·frontend의 develop을 받아 docker compose로 다시 띄운다.
# - GitHub Actions(CI/CD)가 배포 전용 SSH 키로 접속하면 이 스크립트만 실행된다(서버 authorized_keys의 command=).
# - 서버에서 직접 실행해도 같다: bash ~/ovenote/backend/deploy/deploy.sh
#
# 서버 폴더 구성 (README 'CI/CD' 참고)
#   ~/ovenote/backend   ← .env, data/processed/chroma 는 git 밖이라 그대로 남는다
#   ~/ovenote/frontend
set -euo pipefail

# 아래에서 git이 이 파일 자체를 바꿀 수 있다. bash는 스크립트를 읽어 가며 실행하므로,
# 전부 함수 안에 두고 끝에서 exit 해서 바뀐 내용이 실행 중간에 섞이지 않게 한다.
main() {
  local root="${OVENOTE_ROOT:-$HOME/ovenote}"
  local branch="${DEPLOY_BRANCH:-develop}"

  # 두 저장소가 거의 동시에 머지돼도 배포가 겹치지 않게 하나씩
  exec 9>"$root/.deploy.lock"
  echo "== 배포 잠금 대기"
  flock 9

  local repo
  for repo in backend frontend; do
    echo "== $repo: origin/$branch 받기"
    git -C "$root/$repo" fetch --quiet origin "$branch"
    git -C "$root/$repo" checkout --quiet "$branch"
    # 서버에서 손으로 고친 파일이 있으면 여기서 멈춘다(덮어쓰지 않음)
    git -C "$root/$repo" merge --ff-only --quiet "origin/$branch"
    git -C "$root/$repo" log -1 --format='   %h %s'
  done

  cd "$root/backend"
  echo "== docker compose up -d --build"
  docker compose up -d --build --remove-orphans

  wait_until_up
  # 빌드할 때마다 이전 이미지가 쌓여 디스크가 찬다
  docker image prune -f >/dev/null
  docker compose ps
  echo "== 배포 완료"
}

# backend는 뜰 때 migrate·load_menus·load_recipes·collectstatic을 먼저 해서 몇 십 초 걸린다.
# nginx(web)를 거쳐 /api/v1/에 물어보고 5xx(502: backend 아직 안 뜸)가 아니면 뜬 것으로 본다.
wait_until_up() {
  local port code i
  port="$(grep -E '^WEB_PORT=' .env 2>/dev/null | tail -n1 | cut -d= -f2- | tr -d '[:space:]"' || true)"
  port="${port:-8080}"
  for i in $(seq 1 36); do
    code="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$port/api/v1/" || true)"
    if [ "$code" != "000" ] && [ "$code" -lt 500 ]; then
      echo "== 서버 응답 확인 (HTTP $code, ${i}회째)"
      return 0
    fi
    sleep 5
  done
  echo "!! 3분 안에 서버가 응답하지 않았어요(마지막 HTTP $code). 로그:" >&2
  docker compose logs --tail 40 backend >&2
  return 1
}

main "$@"
exit
