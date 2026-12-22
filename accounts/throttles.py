from rest_framework.throttling import AnonRateThrottle, UserRateThrottle


# 중복 확인 API는 "이 이메일이 가입돼 있는지"를 알려주므로 대량 조회(계정 수집)를 막기 위해 IP당 횟수 제한
class CheckDuplicateThrottle(AnonRateThrottle):
    scope = 'check_duplicate'


class SignupThrottle(AnonRateThrottle):
    scope = 'signup'


# 비밀번호 무차별 대입 방지 (IP 기준)
class LoginThrottle(AnonRateThrottle):
    scope = 'login'


# 토큰 재발급도 비밀번호처럼 맞히기 시도를 막는다 (OVENOTE-38)
class TokenRefreshThrottle(AnonRateThrottle):
    scope = 'token_refresh'


# 사진 올리기(버전 사진·프로필 사진 함께): 저장 공간을 채우는 도배 방지 (OVENOTE-38)
class UploadThrottle(UserRateThrottle):
    scope = 'upload'


# 회원 탈퇴는 비밀번호를 확인하므로 맞히기 시도를 막는다 (사용자당, OVENOTE-175)
class WithdrawThrottle(UserRateThrottle):
    scope = 'withdraw'
