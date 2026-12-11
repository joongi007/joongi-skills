# 양자내성암호(PQC)와 알고리즘 교체 (PLAYBOOK §25)

양자내성암호(Post-Quantum Cryptography, PQC) 전환은 공개키 암호부터 점검한다. 충분히 강력한 양자 컴퓨터는 RSA·ECDH·ECDSA 등 현재 쓰는 공개키 암호를 위협한다. 오랫동안 기밀로 남아야 할 데이터는 지금 통신을 수집해 미래에 복호화하는 위험(harvest now, decrypt later)을 먼저 고려한다. NIST는 2026년 12월 고위험 시스템의 전환을 앞당기고 기존 공개키 암호의 폐지 일정을 다시 검토하겠다고 발표했다. 일정은 최신 공식 지침과 프로젝트에 적용되는 규정에서 확인한다. [NIST 전환 보고서 IR 8547](https://csrc.nist.gov/pubs/ir/8547/final) · [NIST 2026년 12월 공지](https://www.nist.gov/pqc/nist-statement-implications-recent-research-cryptographic-security)

## 용도에 따라 선택하기

| 용도 | 적용 기준 |
|---|---|
| TLS 등의 키 합의 | ML-KEM(FIPS 203)은 양쪽이 공유 비밀을 얻는 데 쓴다. TLS 1.3에서는 양쪽 스택이 지원하면 `X25519MLKEM768` 같은 표준 하이브리드 그룹을 검토한다. TLS를 종료하는 CDN·LB·proxy와 그 뒤의 통신을 각각 확인한다. 키 합의에 PQC를 사용해도 인증서 서명은 별도 전환 대상이다. |
| 인증서·코드·문서·메시지 서명 | ML-DSA(FIPS 204)·SLH-DSA(FIPS 205)는 서명용이다. 실제 프로토콜과 발급자·검증기·장비가 지원하는 형식을 확인한 뒤 전환한다. |
| 저장 값·파일·백업 암호화 | 검증된 AEAD(인증된 암호화)를 사용한다. 장기 보호가 필요한 신규 설계에는 제품과 정책에 맞춰 AES-256-GCM을 고려하고 라이브러리나 SDK의 nonce·키별 사용량 제한을 따른다. 공개키로 데이터 암호화 키(DEK)를 감싸거나 전달하는 경로가 있으면 그 부분도 전환 목록에 넣는다. |

[NIST FIPS 203·204·205](https://csrc.nist.gov/news/2024/postquantum-cryptography-fips-approved) · [IETF TLS 1.3 하이브리드 키 합의 RFC 10024](https://www.rfc-editor.org/rfc/rfc10024.html) · [NIST AES-GCM 지침](https://csrc.nist.gov/pubs/sp/800/38/d/final)

## 현재 표준과 그다음 교체 대비하기

1. **암호 사용 목록을 만든다.** TLS·서비스 간 mTLS·서비스 자격과 서명·앱과 백업의 키 래핑을 포함한다. 어디서 어떤 알고리즘·버전·공급자를 쓰는지, 데이터의 기밀 유지 기간과 담당자, 상대 시스템의 지원 여부를 기록한다. 오랫동안 기밀이어야 할 데이터가 지나는 공개 통신부터 우선순위를 검토한다.
2. **지원되는 조합을 검증한다.** 표준을 구현한 라이브러리나 관리형 제품을 사용한다. 실제로 협상한 그룹과 서명 알고리즘, 상대가 미지원일 때의 동작, 패킷·서명 크기와 지연을 확인한다. 하위 호환이 필요하면 허용 범위·종료 시한·관측 지표를 정한다. PQC가 필수인 연결이 해당 조건을 만족하지 못하면 실패를 드러낸다.
3. **암호 민첩성(crypto agility)을 설계한다.** 암호 연산은 검증된 라이브러리·공급자 경계에 모은다. 그 경계에서 허용 알고리즘과 신규 쓰기 설정을 관리한다. 암호문에는 포맷 버전과 키 식별자를 두고, 허용한 형식만 기간을 정해 읽는다. 외부 입력이 임의의 알고리즘을 선택하게 두거나 복호화 실패 시 평문으로 넘어가지 않는다.
4. **다음 표준을 시험할 수 있게 복구까지 검증한다.** 새 형식을 읽을 수 있게 배포한 뒤 신규 쓰기를 전환한다. 혼재 기간의 읽기, 배치 이관 중단·재개, 백업 복원, 구형 형식 종료를 확인한다. 키만 바꿀지 데이터를 다시 암호화할지는 [키 회전·이관 절차](key-and-credential-rotation.md)를 따른다. 표준이 바뀌거나 취약점 공지가 나오면 보유 목록에서 영향과 교체 순서를 다시 판단한다.

[NIST Crypto Agility 지침](https://csrc.nist.gov/pubs/cswp/39/upd1/considerations-for-achieving-crypto-agility/final)

Redis·Valkey와 로컬 파일의 보호는 [저장 암호화](data-at-rest.md), 실행 중 평문과 덤프는 [메모리 수명](memory-secrets.md)을 따른다.
