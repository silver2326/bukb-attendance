# 🏀 BUKB — Boston University Korean Basketball Attendance

모바일 출석 웹사이트: 학생 로그인, 고정 일일 QR, 관리자 기기 기준 10m 위치 확인, 서버 시각 기준 지각비($3/10분), 관리자 출석 관리/학생 명단 일괄 등록, CSV 다운로드.

## 무료 운영 (Render Free + Supabase Free)

- **Render Free**: Python FastAPI 애플리케이션을 HTTPS로 서비스. 15분 사용하지 않으면 잠들며, 처음 접속할 때 다시 켜지는 데 시간이 걸릴 수 있습니다.
- **Supabase Free**: 별도 PostgreSQL에 학생 계정, 비밀번호 **해시**, 관리자 로그인 세션, 출석 내역, 일일 QR 서명 비밀키 저장. Render가 잠들거나 재배포되어도 이 데이터는 사라지지 않습니다.
- Supabase 무료 프로젝트는 활동이 낮으면 **일시 중지될 수 있으며**, 이 경우 Supabase Dashboard에서 재개해야 합니다. 재개 시 기존 데이터가 보존되는 정책이지만 무료 플랜은 자동 백업을 제공하지 않으므로 출석 CSV는 주기적으로 다운로드하세요.
- 무료 서비스는 사용량·성능·일시 중지 등 제한이 있으므로 운영 전에 충분히 테스트하세요. 특히 실내 GPS 10m 판정은 오차가 커서 정상적인 출석도 실패할 수 있습니다.

## 설정 순서

1. [Supabase](https://supabase.com/dashboard)에서 **Free** 프로젝트를 만드세요. DB 비밀번호는 강력하게 설정하고 GitHub/채팅에 올리지 마세요.
2. Supabase 프로젝트의 **Connect** > **Connection string**에서 **Transaction pooler**(IPv4 가능, 보통 포트 6543)의 PostgreSQL URI를 복사하고 `[YOUR-PASSWORD]`를 실제 DB 비밀번호로 바꾸세요. 비밀번호에 `@`, `#`, `?`, `/` 등이 들어가면 URL-encoding이 필요합니다. URI에 `sslmode=require` 옵션을 추가할 수 있습니다. 프로젝트 레퍼런스/호스트는 프로젝트마다 다르니 예시 주소를 사용하지 마세요.
3. GitHub 비공개 저장소 `silver2326/bukb-attendance`로 [Render Blueprint](https://dashboard.render.com/blueprint/new?repo=https://github.com/silver2326/bukb-attendance)를 생성합니다. 서비스 플랜은 **Free**이며 유료 디스크/DB가 없습니다.
4. Render 배포 화면에서 **DATABASE_URL**에 Supabase PostgreSQL URI, **ADMIN_PASSWORD**에 자신만 아는 12자 이상의 관리자 비밀번호를 직접 입력하세요. 둘 다 GitHub에 커밋하지 않습니다. `ADMIN_USERNAME`의 기본값은 `coach`입니다.
5. 배포가 완료되면 `https://<render-host>.onrender.com`에서 `coach` 계정으로 로그인하고 **관리자 화면 > 학생 명단 일괄 등록**에 `이름,아이디` 형식으로 명단을 입력하세요. 등록할 때 생성된 학생별 초기 비밀번호는 학생 본인에게만 전달하세요.
6. 실제 체육관에서 관리자 화면의 QR 표시 기기에 위치 권한을 허용하고, 학생 휴대폰에서 QR을 스캔해 출석 테스트하세요.

**중요**: Supabase 프로젝트가 없거나 `DATABASE_URL`을 설정하지 않으면 Render에서 앱이 시작되지 않도록 했습니다. 임시 SQLite에 학생 계정이 저장되어 사라지는 사고를 막기 위해서입니다.

## 로컬 테스트 (SQLite)

```bash
python -m pip install -r requirements.txt
ADMIN_PASSWORD='your-local-test-password' uvicorn app:app --reload
python -m pytest -q
```

로컬에서는 `DATABASE_URL`이 없으면 `data/courtcheck.sqlite3` SQLite 파일을 사용합니다. Render 운영 시에는 `REQUIRE_DATABASE_URL=true`가 설정됩니다.

## 데이터 및 보안 설계

- 모든 학생 정보와 출석 기록은 Supabase의 **비공개 `bukb` 스키마**에 저장됩니다. 브라우저에 Supabase 키를 제공하지 않으며, 서버에서만 DB 비밀번호로 접근합니다.
- 세션 토큰은 HTTP-only 보안 쿠키를 사용합니다. 학생 비밀번호는 PBKDF2 해시로 저장합니다.
- `DATABASE_URL`, `ADMIN_PASSWORD`, `.env` 등 **실제 비밀값은 GitHub에 올리지 마세요**.
- QR 서명 비밀키도 PostgreSQL에 저장하여 무료 웹 서버가 재시작되어도 유지됩니다.
- 학생 계정 하나는 하루 한 번 출석합니다. 동일 브라우저에서 다른 학생 계정으로 재출석하는 것도 제한하지만 브라우저 식별은 우회할 수 있으므로 완전한 부정 출석 방지 수단은 아닙니다.
- 일일 출석 확인 시간은 오후 6시부터 자정까지이며 18:03:00까지 지각비가 없습니다. 그 이후 10분 구간당 $3로 계산합니다. 예: 6:04 → $3, 6:11 → $6, 6:22 → $9.
