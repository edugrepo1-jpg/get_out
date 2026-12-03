# Importar OTA assinada para o Studio

O workflow **Build ColorOS 17 Port** tem dois caminhos. O build normal recebe o link da OTA OnePlus e continua gerando a ROM. A importação recebe o ZIP Sleepyhead já assinado na estação offline e gera o manifesto pequeno que o Studio consulta pelo GitHub.

1. Gere o candidato no repositório da ROM com o modelo exato e o commit da build-base. Assine o ZIP offline e use os mesmos bytes nos dois espelhos.
2. Configure a variável do repositório `SLEEPYHEAD_OTA_MIRROR_HOSTS` com os nomes DNS exatos, separados por espaços. Inclua os endereços que hospedam os ZIPs e as assinaturas separadas.
3. No workflow, selecione um `TARGET` específico, informe o commit da build de destino em `SOURCE_REF` e cole o JSON de lançamento em `SIGNED_OTA_RELEASE`. Deixe `DEBUG` e `VERIFY_OTA_BASE` desativados.
4. Abra a execução na aba **Builds do get_out** do Studio. Importe o manifesto `sleepyhead-ota-manifest-<alvo>` e siga para o verificador independente e a revisão. O Studio atualmente confere execuções de `build.yml` da branch `main`.

O JSON inclui `format` com valor `recovery`, `package` com o nome do ZIP assinado, `source` com o commit de destino, `version`, `sequence`, `date` em ISO, `size` em bytes, `sha256`, `changelog` como lista de linhas e `mirrors` como dois objetos com `url` e `signature`. Use URLs HTTPS diretas. As URLs e o changelog entram no artefato desse repositório público. Use um destino autorizado para essa etapa e mantenha credenciais fora do descritor.

A importação confere o tamanho, o SHA-256, os metadados de versão do ZIP e o formato do rodapé Android. A estação de verificação do Studio confere a assinatura criptográfica, o segundo espelho e a política do modelo antes de permitir publicação.
