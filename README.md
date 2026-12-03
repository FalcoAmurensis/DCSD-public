# DCSD (DCInside Shit Detector)

## Overview

DCSD는 디시인사이드 마이너 갤러리 관리자를 위한 이미지 기반 자동 관리 도구입니다.
일명 [똥빌런][namuwiki]이라 불리는 악성 이미지 게시 행위에 초 단위로 대응하기 위해
개발되었습니다.

## Features

- **실시간 게시물 모니터링** — 지정한 갤러리의 새 게시물과 첨부 이미지를 수집합니다.
- **이중 모델 판정** — 서로 다른 두 모델로 악성 이미지를 탐지하고 교차 검증합니다.
- **자동 삭제** — 최종 판정에 따라 게시물을 삭제합니다.
- **Discord 연동** — [Discord 웹훅][discord]으로 알림을 보냅니다.
- **Dry Run** — 실제 게시물을 삭제하지 않고 탐지 결과를 확인할 수 있습니다.
- **CPU/GPU 추론** — 하드웨어 환경에 맞춰 추론 모드를 선택할 수 있습니다.

## Detection Pipeline

DCSD는 탐지 성능과 오탐 방지 사이의 균형을 위해 두 단계로 이미지를 판정합니다.

### Stage 1. Image Classification

1차 판정에는 Hugging Face에 공개된 [Shit Detector][shit-detector] 모델을 사용합니다.
수집한 이미지의 분류 점수가 설정한 임계값 이상이면 2차 판정으로 넘깁니다.
1차 모델은 위양성이 발생할 수 있으므로 잠재적인 대상 이미지를 선별하는 데 사용합니다.

### Stage 2. Multimodal Verification

별도의 이미지·텍스트 멀티모달 모델로 이미지의 의미적 특성을 추가로 검증합니다.
두 단계의 판정 결과를 바탕으로 최종 삭제 대상으로 판단한 게시물만 자동으로 삭제합니다.

## Moderation Policy

DCSD는 관리자의 판단을 보조하고 반복적인 관리 업무를 줄이도록 설계되었습니다.

- 자동 조치의 범위는 게시물 삭제로 제한됩니다.
- 작성자 차단이나 추가 제재 여부는 관리자가 직접 판단합니다.
- 위양성(False Positive)과 위음성(False Negative)이 모두 발생할 수 있습니다.

## Public Repository Policy

이 저장소는 DCSD의 공개 배포용 저장소입니다. 여러 커뮤니티에서 반복되는 악성 이미지
게시 행위에 탐지 정보가 악용되는 것을 줄이기 위해 일부 모델 정보와 판정 정책,
세부 구현은 비공개로 관리합니다.

<!-- markdownlint-disable-next-line MD033 -->
운영 파일은 <ins>별도 연락을 통해 인증된 관리자에게만 제공합니다</ins>.

**연락처** — 추후 안내

## Disclaimer

DCSD는 디시인사이드와 공식적인 관계가 없는 독립적인 개인 개발 프로젝트입니다.
본인이 관리 권한을 보유한 갤러리에서 서비스 이용약관과 관련 정책을 준수하며
사용해 주세요. 관리자는 자동 판정의 한계를 고려해 운영 결과를 지속적으로
확인해야 합니다.

## Credits

- [Shit Detector][shit-detector] — 1차 이미지 분류 모델
- [Discord][discord] — 웹훅 알림 서비스

[namuwiki]: https://namu.wiki/w/%EB%98%A5%EB%B9%8C%EB%9F%B0
[shit-detector]: https://huggingface.co/cstria0106/shit-detector
[discord]: https://docs.discord.com/developers/resources/webhook
