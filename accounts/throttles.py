from rest_framework.throttling import AnonRateThrottle


# 중복 확인 API는 "이 이메일이 가입돼 있는지"를 알려주므로 대량 조회(계정 수집)를 막기 위해 IP당 횟수 제한
class CheckDuplicateThrottle(AnonRateThrottle):
    scope = 'check_duplicate'


class SignupThrottle(AnonRateThrottle):
    scope = 'signup'


# 비밀번호 무차별 대입 방지 (IP 기준)
class LoginThrottle(AnonRateThrottle):
    scope = 'login'
