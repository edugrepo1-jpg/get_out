# Importar OTA assinada para o Studio

## Assinatura automática do r8s pelo GitHub

Ao concluir uma build de OTA da `main` com `TARGET=r8s`, o workflow
**Sign Recovery OTA and prepare Studio draft** recebe o artefato cifrado e os
fatos da execução. Ele confere a origem e a tentativa, usa o certificado Recovery
fixado, assina o ZIP e envia partes de até 1900 MiB a uma Release privada. O
Studio recebe o manifesto pelo fluxo automático e mantém a aprovação da
distribuição na Bancada. O mesmo workflow pode receber o ID de uma build já
concluída para assinar seus artefatos sem compilar a ROM novamente.

Restrinja `ota-android-signer-r8s` à branch `main` e configure
`SLEEPYHEAD_R8S_CANDIDATE_AGE_IDENTITY`, `SLEEPYHEAD_R8S_ANDROID_KEY_ENCRYPTED`
e `SLEEPYHEAD_R8S_ANDROID_PASSWORD` somente nesse ambiente. A variável de
repositório `SLEEPYHEAD_OTA_ANDROID_SIGNER_ACTOR` identifica o mantenedor
autorizado a disparar a build. O job de assinatura usa um runner hospedado
separado do job de compilação e remove a chave temporária antes de enviar os
arquivos. As chaves TUF continuam no publicador do Studio.

### Enviar um ZIP assinado ao Studio via GitHub Releases

Faça a assinatura Android na estação autorizada. Use o ZIP assinado da execução que
gerou o artefato `sleepyhead-ota-unsigned-<aparelho>` e os fatos autenticados
`sleepyhead-ota-candidate-facts-<aparelho>-<tentativa>`. A estação precisa do
`gh`, do OpenSSL e de uma credencial `GH_TOKEN` restrita a este repositório, com
`Contents: write` e `Actions: write` para criar o rascunho e iniciar a importação.

```sh
python3 .github/scripts/signed-ota-intake.py submit \
  --run ID_DA_BUILD --device r8s --package /estacao/Aurora-assinada.zip \
  --version 17.1 --notes /estacao/changelog.txt
```

O envio usa a data e a sequência do timestamp da build, salvo sequência informada
com `--sequence`. A versão usa o prefixo do commit quando `--version` fica vazio.
As partes têm até 1900 MiB. O comando verifica o certificado e os bytes originais
do ZIP, salva uma Release privada e roda somente a importação do manifesto.
O Studio recebe a proposta com vínculo à build original. A liberação segue pela
Bancada, com a verificação independente e a passkey. A chave Android fica na estação.

## Importação por dois espelhos

A importação antiga por dois espelhos usa `SIGNED_OTA_RELEASE`. Use esse fluxo apenas para pacotes mantidos nesses espelhos.

1. Gere o candidato no repositório da ROM com o modelo exato e o commit da build-base. Assine o ZIP offline e use os mesmos bytes nos dois espelhos.
2. Configure a variável do repositório `SLEEPYHEAD_OTA_MIRROR_HOSTS` com os nomes DNS exatos, separados por espaços. Inclua os endereços que hospedam os ZIPs e as assinaturas separadas.
3. No workflow, selecione um `TARGET` específico, informe o commit da build de destino em `SOURCE_REF` e cole o JSON de lançamento em `SIGNED_OTA_RELEASE`. Deixe `DEBUG` e `VERIFY_OTA_BASE` desativados.
4. Abra a execução na aba **Builds do get_out** do Studio. Importe o manifesto `sleepyhead-ota-manifest-<alvo>` e siga para o verificador independente e a revisão. O Studio atualmente confere execuções de `build.yml` da branch `main`.

O JSON inclui `format` com valor `recovery`, `package` com o nome do ZIP assinado, `source` com o commit de destino, `version`, `sequence`, `date` em ISO, `size` em bytes, `sha256`, `changelog` como lista de linhas e `mirrors` como dois objetos com `url` e `signature`. Use URLs HTTPS diretas. As URLs e o changelog entram no artefato desse repositório público. Use um destino autorizado para essa etapa e mantenha credenciais fora do descritor.

A importação confere o tamanho, o SHA-256, os metadados de versão do ZIP e o formato do rodapé Android. A estação de verificação do Studio confere a assinatura criptográfica, o segundo espelho e a política do modelo antes de permitir publicação.

## Gerar um candidato no GitHub

Preencha `OTA_LINK`, `TARGET`, `SOURCE_REF`, `OTA_MODEL` e `OTA_BASE_REVISION`. O modelo tem de constar no `device.json` da source selecionada. `SOURCE_REF` é o commit de destino e `OTA_BASE_REVISION` é o commit exato já instalado. Esse fluxo usa a raiz pública da origem OTA com a impressão SHA-256 aprovada pela equipe em `SLEEPYHEAD_OTA_ROOT_SHA256`. Configure também `SLEEPYHEAD_OTA_CANDIDATE_RECIPIENT` com o destinatário público age da estação de assinatura.

O candidato fica no artefato `sleepyhead-ota-unsigned-<alvo>`, cifrado para o assinador. Para alvos provisionados fora do workflow automático, recupere o ZIP na estação autorizada com `age --decrypt -i CAMINHO_DA_IDENTIDADE --output CANDIDATO_UNSIGNED.zip ARQUIVO.zip.age`, confira o modelo e a base e aplique a assinatura OTA. As chaves privadas age e OTA ficam no assinador. O upload ocorre depois da assinatura.

## Preparar uma ROM-base para homologação

Selecione um alvo ou `all`, um commit completo e o link da OTA doadora. Use `VERIFY_OTA_BASE` para construir somente a imagem de sistema e exportar o relatório de confiança. Use `BUILD_OTA_BASE` para gerar também o ZIP completo cifrado com age para a estação. A build normal continua com o fluxo existente de publicação. As duas opções de base são exclusivas entre si.

O workflow confere o SHA-256 da raiz pública antes de construir. Enquanto a origem de metadados responde 404 no bootstrap, usa a raiz pública do commit de bootstrap fixado. A conferência mantém o mesmo SHA-256 aprovado. A imagem precisa da integração do app atualizador e de homologação em hardware antes da distribuição oficial.
