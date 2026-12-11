# DB·캐시·로컬 파일 저장 암호화 (PLAYBOOK §25)

운영 데이터가 남는 위치를 먼저 그린다. 데이터 파일·별도 로그 볼륨·복제본·스냅샷·백업·내보내기마다 암호화 계층과 키 소유자를 명시한다. 보관하는 운영 데이터에는 지원되는 저장 암호화를 기본으로 적용하고, 민감한 필드는 필요한 신뢰 경계까지 고려해 별도 보호한다.

| 계층 | 적용 후보 | 확인할 범위 |
|---|---|---|
| 디스크·볼륨 | 관리형 스토리지, 암호화 CSI StorageClass, 자체 운영의 LUKS 등 | 사용 중인 실제 볼륨과 새 복제본·스냅샷에 설정이 적용되는지 확인한다. 마운트된 볼륨에서는 권한 있는 프로세스가 데이터를 읽을 수 있다. |
| 엔진의 TDE(Transparent Data Encryption) | 지원하는 엔진과 관리형 제품 | 예를 들어 MySQL InnoDB는 tablespace와 redo·undo 로그 등의 적용 범위를 확인하고 binlog·논리 dump는 별도로 확인한다. PostgreSQL이나 Valkey에 같은 설정이 있다고 가정하지 않는다. |
| 필드·값 암호화 | 앱과 별도 신뢰 경계의 키 관리, 지원되는 DB 필드 암호화 | DB 운영자에게도 평문을 제공할 수 없다면 앱에서 암호화하고 암호문을 보낸다. DB에서 복호화하는 기능은 DB 프로세스와 권한 있는 운영자를 신뢰하는 경우에 쓴다. 검색·정렬·집계·마이그레이션 비용을 함께 검토한다. |

## PostgreSQL과 Redis·Valkey

- PostgreSQL은 공식 문서의 볼륨·필드 암호화 옵션을 기준으로 배포 제품을 확인한다. PostgreSQL을 CloudNativePG로 운영하면 실제 DB PVC와 별도 WAL PVC에 암호화 StorageClass를 사용한다. 오브젝트 스토리지로 보내는 base backup·WAL 아카이브에도 해당 저장소의 암호화 정책을 적용한다. [PostgreSQL 암호화 옵션](https://www.postgresql.org/docs/current/encryption-options.html) · [MySQL InnoDB TDE](https://dev.mysql.com/doc/refman/8.4/en/innodb-data-encryption.html)
- 자체 운영 Valkey는 RDB 스냅샷, AOF와 재작성 중 생기는 파일, 백업이 저장되는 볼륨을 확인한다. 관리형 제품은 저장 암호화 대상과 고객 관리 키 지원, 기존 클러스터에 적용할 때 필요한 이관 절차를 확인한다. 재생성할 수 있는 캐시는 persistence 비활성화를 비교하고, 이후에도 dump·로그 등 데이터가 남는 경로를 확인한다. [Valkey persistence](https://valkey.io/topics/persistence/) · [관리형 Valkey 저장 암호화 예시](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/at-rest-encryption.html)
- 민감한 데이터는 필요한 항목만 캐시한다. Redis·Valkey에 저장할 때는 앱에서 암호화한 값을 전송하고 읽을 때만 복호화한다. 캐시 서버에 복호화 키나 KMS 접근 권한을 주지 않는다. Redis key 이름, 인덱스, 로그에도 민감한 값이 드러나지 않게 하고 TTL·ACL·TLS를 함께 적용한다. 캐시에서 필터링이나 정렬을 해야 한다면 그 값까지 캐시해야 하는지 먼저 판단한다. [Redis 보안 가이드](https://redis.io/docs/latest/operate/oss_and_stack/management/security/)

## 로컬 파일

- 앱의 토큰·자격은 가능하면 OS 자격증명 저장소에 맡긴다. 큰 파일이나 DB는 검증된 SDK로 파일 자체를 암호화하고 키는 OS 자격증명 저장소나 별도 KMS에서 관리한다. 복구가 필요하면 격리된 환경에서도 승인된 복구 경로로 열 수 있는지 확인한다.
- 디스크 암호화와 제한된 파일 권한을 기본으로 적용한다. 민감한 원본이 임시 파일·크래시 덤프·백업·동기화 폴더에 남는지도 확인한다.

## 키와 복구

- KMS/HSM은 암호화 키를 관리한다. 앱 수준에서는 검증된 라이브러리 또는 공급자 SDK로 envelope encryption을 적용하고 암호문과 함께 래핑된 데이터 키·키 식별자·필요한 버전을 보관한다. 비밀번호·토큰 발급 및 주입은 [Secret Manager 지침](config-secrets.md)을 따른다.
- 키 관리자, 평시 사용 계정, 백업 복구 계정의 권한을 나눈다. 회전 뒤 새 데이터에 쓰는 키와 기존 백업의 복호화 경로를 함께 확인한다. 복구에 필요한 백업이 남아 있으면 기존 키를 비활성화하거나 삭제하기 전에 모든 영향 대상을 검증한다.
- 실제 볼륨·백업 메타데이터와 격리 복원으로 적용을 확인한다. 기존 볼륨이 자동으로 바뀌는지 확인하고, 이관이 필요하면 복원·전환·롤백을 검증한다. 키 접근이 제한된 계정의 거절, 회전 전 백업 복원, 새 키 적용, 키 서비스 일시 장애 시 동작을 점검한다. 앱·DB·캐시의 실행 중 평문, 인가된 API 응답과 로그는 별도 경계에서 보호한다.
- 기존 데이터의 키 이관과 KEK·DEK 노출 시 재암호화 범위는 [키 회전 가이드](key-and-credential-rotation.md)를 따른다.
- 공개키 기반 키 합의·키 래핑·서명의 전환과 이후 알고리즘 교체는 [양자내성암호와 암호 민첩성](post-quantum-cryptography.md)을 따른다.
