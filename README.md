# SpiderPics

Catálogo web de fotos e vídeos com descoberta manual via SearXNG Guard. Python 3 e SQLite, sem dependências Python externas.

## Instalar

No servidor Debian/systemd, com SearXNG Guard disponível em `127.0.0.1:8890`:

```bash
git clone https://github.com/lucaslucian/spiderpics.git /opt/spiderpics
cd /opt/spiderpics
sudo bash install.sh
```

O instalador solicita os endereços IPv4 privados de escuta (separados por vírgula), a porta **3006** e a senha de administração. É possível informar os endereços pela variável `SPIDERPICS_BIND` durante a instalação; os valores ficam apenas no servidor. O serviço inicia após o boot, mas **nenhuma busca ou validação inicia automaticamente**. Acesse o endereço exibido pelo instalador.

## Usar

- **Visão geral → Iniciar / continuar**: começa uma rodada manual de descoberta, domínio por domínio, via Guard.
- **Atividade recente**: últimas 20 ações, atualizadas a cada 3 segundos na visão geral.
- **Pausar**: encerra após a consulta ou tratamento corrente; a posição fica persistida. Uma reinicialização não inicia buscas nem tratamento automaticamente. Use Iniciar / continuar para retomar.
- **Últimas buscas**: coleta todas as páginas da rodada até o limite configurado (0 = todas, padrão) ou até o número configurado de respostas vazias ou repetidas consecutivas. Cada página tem seus metadados gravados no SQLite junto com o avanço de posição, antes de qualquer classificação. Somente depois da coleta completa começa o tratamento local. Páginas já gravadas não são consultadas novamente na retomada. A atualização do catálogo e a marcação da página como tratada também são atômicas. O conteúdo temporário das páginas é removido após o tratamento; as últimas 10 rodadas concluídas mantêm contagens e histórico, além da rodada pendente. Alterações do intervalo valem no próximo sorteio, sem encurtar uma espera já registrada; as demais configurações valem para a próxima rodada nova; redefinir a posição descarta explicitamente a rodada pendente.
- **Configurações**: intervalo aleatório de 30 a 40 s por padrão (mínimo e máximo configuráveis; sorteado novamente a cada consulta e preservado após reinícios), páginas por domínio, domínios habilitados, idioma, janela opcional (padrão nenhuma), termos complementares, porta local do Guard, timeouts e prazos mínimos de reverificação manual.
- **Revisar**: resultados com indicação explícita de publicação em metadados; aprovação exige autorização.
- **Catálogo → Adicionar link**: inclua um endereço HTTPS de provedor suportado que você tenha direito de catalogar. Links MEGA exigem chave completa fornecida.
- **Verificar**: consulta manual de metadados do provedor para mídia aprovada, com HTTP HEAD para links sem integração ou sem metadados conclusivos. Não baixa os originais, não segue redirecionamentos, não cataloga arquivos de pastas nem adivinha chaves. HTML acessível não comprova que o arquivo está disponível. Para MEGA, confirme pelo site original.

A lista negra persistente ignora links com extensão inequívoca de arquivo não-mídia, ou tipo não-mídia confirmado por HTTP HEAD manual. Guarda identificadores hash, provedor e motivo, sem armazenar links não aprovados na lista negra. Páginas HTML de compartilhamento, tipo desconhecido, erro ou redirecionamento não são prova de arquivo não-mídia. Os buscadores ainda podem retornar links excluídos; o tratamento local os ignora sem consultá-los diretamente.

O projeto não presume que um resultado indexado seja consentimento de publicação: links sem indicação de divulgação não entram na área de revisão, e não são baixados ou expandidos automaticamente. O catálogo armazena apenas metadados aprovados ou candidatos para revisão. Não extrai arquivos individuais de pastas. O catálogo pode exibir miniaturas de mídias aprovadas diretamente no navegador quando o provedor fornece um link de prévia, ou quando um link de imagem é direto. Nenhuma foto, vídeo ou miniatura é baixada, intermediada ou armazenada pelo servidor SpiderPics; apenas URLs e metadados ficam no banco. Previews bloqueados ou indisponíveis exibem um cartão padrão. Vídeos abrem no provedor original, sem player embutido.

## Metadados

Pixeldrain, pCloud e Yandex Disk usam as APIs de metadados de links acessíveis sem credencial local. O tratamento não percorre pastas; respostas de metadados são limitadas e informações de filhos são descartadas. Google Drive usa a API oficial quando uma chave própria está configurada, caso contrário permanece com HEAD. A API pode não dar acesso a todos os links. Para ativá-la, habilite Drive API em um projeto seu e coloque uma chave restrita à API em `/etc/spiderpics-metadata.env`, arquivo root com modo 0600:

```ini
SPIDERPICS_GOOGLE_API_KEY=CHAVE_DO_SEU_PROJETO
```

Reinicie o serviço após configurar. Não inclua credenciais no repositório. O catálogo exibe nome, MIME, tamanho e origem dos metadados quando disponíveis. URLs de miniaturas são exibidas no navegador apenas quando compatíveis, sem proxy ou cache no servidor. Os adaptadores não iniciam consultas sozinhos: use Verificar em um link aprovado. Respostas de acesso negado ou limite de requisições mantêm o item pendente, sem tentar contornar o bloqueio.

## Atualizar

```bash
cd /opt/spiderpics
git pull --ff-only && sudo bash install.sh
```

Configurações, credenciais e catálogo são preservados em `/var/lib/spiderpics` e `/etc/spiderpics.env`. O processo usa uma conta de serviço própria. O instalador não altera o StreamRadar, SearXNG ou Guard.

## Diagnóstico

```bash
systemctl status spiderpics --no-pager
journalctl -u spiderpics -n 50 --no-pager
```

Para redefinir a senha:

```bash
sudo -u spiderpics env SPIDERPICS_STATE=/var/lib/spiderpics python3 /opt/spiderpics-app/app.py reset-auth
sudo systemctl restart spiderpics
```

## Testes

```bash
python3 -B test_core.py
```

Os testes não fazem buscas reais. A disponibilidade dos provedores depende do Guard e de seus limites; a validação em produção deve ser feita pelo administrador.
