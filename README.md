# SpiderPics

Catálogo web de fotos e vídeos com descoberta manual e agendada via SearXNG Guard. Python 3 e SQLite, sem dependências Python externas.

## Instalar

No servidor Debian/systemd, com SearXNG Guard disponível em `127.0.0.1:8890`:

```bash
git clone https://github.com/lucaslucian/spiderpics.git /opt/spiderpics
cd /opt/spiderpics
sudo bash install.sh
```

O instalador solicita os endereços IPv4 privados de escuta (separados por vírgula), a porta **3006** e a senha de administração. É possível informar os endereços pela variável `SPIDERPICS_BIND` durante a instalação; os valores ficam apenas no servidor. O serviço inicia após o boot. A busca e a verificação são agendadas por padrão a cada 6 horas, com a primeira execução logo após a instalação/atualização que ativa o agendamento. Acesse o endereço exibido pelo instalador.

## Usar

- **Visão geral → Iniciar busca e verificação**: inicia manualmente a descoberta via Guard e o worker de verificação. Os dois têm controles de pausa independentes. A mesma operação inicia automaticamente a cada 6 horas (configurável ou desativável). O prazo fica no SQLite, inclusive em reinícios; uma execução manual reinicia a contagem. Se o prazo vencer com uma busca em execução, não há workers duplicados. Pausar interrompe a rodada atual, não desativa o próximo ciclo; desative o agendamento nas configurações se quiser manter tudo manual.
- **Atividade recente** e **Log da verificação**: últimas 20 ações em cada painel, atualizadas a cada 3 segundos na visão geral. Mostram a fila, resultados, bloqueios e o motivo de cada adiamento.
- **Pausar**: encerra após a consulta ou tratamento corrente; a posição fica persistida. Uma reinicialização não inicia buscas nem tratamento automaticamente. Use Iniciar / continuar para retomar.
- **Últimas buscas**: coleta todas as páginas da rodada em lotes alternados de cinco páginas por padrão, até o limite configurado de quinze páginas por consulta (0 = todas) ou até o número configurado de respostas vazias ou repetidas consecutivas. Cada página tem seus metadados gravados no SQLite junto com o avanço de posição, antes de qualquer classificação. Cada página é tratada logo após sua gravação, em uma transação separada, liberando candidatos para o worker de verificação enquanto a coleta continua. Respostas parciais com resultados são aproveitadas mesmo quando um buscador falha. Respostas inconclusivas (sem resultados e com avisos) adiam apenas aquela consulta, mantendo a página e o prazo de nova tentativa em disco (60 s, com aumento progressivo; após três respostas inconclusivas na mesma página, a consulta fica para o próximo ciclo, preservando a posição); as demais consultas continuam. Se todas estiverem adiadas, o worker aguarda até o próximo prazo. Nas novas tentativas, utiliza apenas mecanismos gerais ativos e liberados conforme o estado do Guard, sem contornar suas suspensões. Uma suspensão global do Guard adia as consultas restantes para o próximo ciclo. Páginas com resultados fora do domínio ou apenas de navegação contam como vazias para terminar consultas improdutivas. Na retomada, páginas pendentes são tratadas antes da próxima consulta. Páginas já gravadas não são consultadas novamente na retomada. A atualização do catálogo e a marcação da página como tratada também são atômicas. O conteúdo temporário das páginas é removido após o tratamento; as últimas 10 rodadas concluídas mantêm contagens de candidatos, exclusões, triagem, resultados restritos, inválidos e duplicados, além da rodada pendente. Alterações do intervalo valem no próximo sorteio, sem encurtar uma espera já registrada; as demais configurações valem para a próxima rodada nova; redefinir a posição descarta explicitamente a rodada pendente.
- **Configurações**: intervalo aleatório de 30 a 40 s por padrão (mínimo e máximo configuráveis; sorteado novamente a cada consulta e preservado após reinícios), limite de páginas por consulta (15), páginas consecutivas antes de alternar (5), compartilhadores e prefixos editáveis (um por linha), idioma, janela temporal (padrão 30 dias, quando suportada pelo buscador), termos complementares opcionais (padrão vazio), porta local do Guard, timeouts e prazos mínimos de reverificação, agendamento e perfis complementares.
- **Triagem**: resultados que passaram pelo filtro de URLs mas não têm confirmação suficiente de publicação. Mostra apenas metadados do buscador, sem abrir links ou miniaturas e sem consultar o provedor. Após confirmar autorização individualmente, o item entra na fila de verificação. Conteúdos com sinais de privacidade, vazamento ou restrição são excluídos.
- **Revisar**: resultados encaminhados após a checagem inicial. A aba **Confirmados** reúne fotos/vídeos com disponibilidade indicada por metadados ou HEAD dentro do prazo de reverificação (7 dias por padrão); o botão Aprovar confirma a autorização para catalogar. A aba **Precisam de inspeção** reúne verificações inconclusivas ou vencidas. Utilize **Autorizar visualização** para inspecionar o original, confirme manualmente o tipo e o acesso à mídia, ou encaminhe para nova verificação. A aprovação manual registra a data da inspeção, sem transformar o resultado automático em disponibilidade confirmada. Títulos, HTML e miniaturas isoladamente não confirmam que uma mídia está disponível. A API aplica a mesma regra.
- **Catálogo → Adicionar link**: inclua um endereço HTTPS de provedor suportado que você tenha direito de catalogar. Novos links manuais passam pela fila de verificação e pela revisão antes de entrar no catálogo. Links MEGA exigem chave completa fornecida.
- **Verificar**: consulta manual de metadados do provedor para mídia aprovada, com HTTP HEAD para links sem integração ou sem metadados conclusivos. Não baixa os originais, não segue redirecionamentos, não cataloga arquivos de pastas nem adivinha chaves. HTML acessível não comprova que o arquivo está disponível. Para MEGA, confirme pelo site original.

A lista negra persistente também ignora páginas genéricas dos compartilhadores (login, suporte, termos, navegação e outras páginas institucionais). O filtro não envia caminhos desconhecidos à lista negra apenas por não reconhecer o formato. Ignora links com extensão inequívoca de arquivo não-mídia, ou tipo não-mídia confirmado por metadados ou HTTP HEAD. Guarda identificadores hash, provedor e motivo, sem armazenar links não aprovados na lista negra. Páginas HTML de compartilhamento, tipo desconhecido, erro ou redirecionamento não são prova de arquivo não-mídia. Os buscadores ainda podem retornar links excluídos; o tratamento local os ignora sem consultá-los diretamente.

A atualização da regra de aprovação encaminha registros anteriormente catalogados sem confirmação de volta à fila ou à revisão, mantendo seus links e autorização; nenhum registro é apagado por essa migração. Aprovações confirmadas continuam no catálogo. A reverificação regular continua, e novas tentativas respeitam o intervalo e os bloqueios dos provedores.

O projeto não presume que um resultado indexado seja consentimento de publicação: links sem indicação de divulgação ficam na triagem, sem consulta automática ao provedor ou prévia. O banco armazena os links e metadados mínimos dos candidatos de triagem, de revisão e aprovados; links brutos e miniaturas ficam ocultos até a autorização individual de inspeção ou aprovação. Não extrai arquivos individuais de pastas. O catálogo pode exibir miniaturas de mídias aprovadas diretamente no navegador quando o provedor fornece um link de prévia, ou quando um link de imagem é direto. As buscas e a verificação automática não baixam fotos, vídeos ou miniaturas. A abertura normal usa o navegador; a abertura manual pelo servidor transmite mídia direta ou miniatura autorizada sem salvar arquivos nem cache. Previews bloqueados ou indisponíveis exibem um cartão padrão.

## Consultas
A descoberta usa um prefixo de URL por consulta, priorizando páginas de visualização de arquivos. Prefixos são editáveis em **Configurações → Compartilhadores e consultas**, um por linha (host/caminho ou site:https://host/caminho). Formatos curtos ou baseados em parâmetros não têm prefixo de arquivo uniforme e usam a consulta de domínio. Cada prefixo tem sua própria posição e limite de páginas. Além da consulta ampla, os perfis opcionais Imagens e Vídeos fazem consultas complementares por extensões comuns no texto indexado, com posição e limite independentes (3 páginas por perfil e prefixo por padrão). O suporte a esses termos e operadores depende de cada motor. Após cinco páginas, passa para outra consulta ainda pendente e depois retoma da posição salva. Uma rodada limitada ou com janela temporal começa na primeira página; pausas na mesma rodada retomam o lote exato. A janela de 30 dias é enviada ao Guard, sem garantia da data original de publicação caso o motor não suporte filtragem temporal. Nenhuma chave ou parâmetro é inferido; não são pesquisados endpoints de download. O suporte a prefixos depende da interpretação de cada buscador.

Na primeira atualização para esse formato, posições antigas são reiniciadas, hashes de exclusões genéricas anteriores são liberados para nova classificação, e páginas ainda não tratadas são preservadas. Os resultados brutos descartados em rodadas antigas não podem ser recuperados, mas podem ser redescobertos pela nova busca. O catálogo, exclusões comprovadamente não-mídia, cooldown e histórico permanecem. Na atualização para rotação de consultas, a rodada antiga sem rotação é encerrada preservando páginas pendentes para tratamento local, e a rodada nova utiliza os limites e janela recentes.

## Qualidade da descoberta

O painel apresenta, por rodada, resultados atribuídos a cada buscador, links de compartilhamento relevantes e avisos (um resultado pode ter vários buscadores). Também apresenta páginas, candidatos novos, triagem, duplicados, descartados e consultas adiadas por provedor. O filtro de identificação distingue tipo confirmado por metadados/HEAD, provável e desconhecido. A verificação prioriza candidatos de foto e vídeo, sem alterar os controles de autorização.

## Metadados

Pixeldrain, pCloud e Yandex Disk usam APIs de metadados sem conta, chave de API ou credencial local. Não há suporte a APIs autenticadas. Google Drive usa HTTP HEAD e, somente para páginas de visualização que retornem HTML, uma leitura limitada a 128 KiB do HTML para extrair título e metadados comuns. O título é um indício, não confirmação de MIME. Nenhum JavaScript é executado, nenhum recurso da página ou arquivo de mídia é solicitado, não há cookies, login ou redirecionamentos automáticos. Pastas não são expandidas e informações de filhos eventualmente retornadas pelas APIs são descartadas.

MediaFire, Dropbox, 4shared, Box e GoFile também tentam ler metadados limitados do HTML em rotas conhecidas de visualização, somente após HEAD indicar HTML acessível, sem seguir redirecionamentos nem ler mídia. O título e a miniatura sugerem um tipo, mas não confirmam a disponibilidade do arquivo.

O catálogo exibe nome, MIME, tamanho e origem dos metadados disponíveis em **Detalhes e link**. A classificação usa extensão, título, descrição indexada, nome e MIME do provedor (prioritário). Inclui fotografia, captura de tela, ilustração, animação, vídeo, gravação, clipe e não identificado, além de indícios de arquivos não-mídia. O filtro de categorias e a pesquisa por formato permitem separar esses registros. Classificações por texto são inferências, não confirmação do conteúdo. Registros existentes são reclassificados localmente, sem nova consulta ao provedor. URLs de miniaturas são exibidas apenas quando compatíveis; a abertura manual por servidor é opcional, sem cache. Os adaptadores respeitam a fila e os controles de autorização: use Verificar em um link aprovado ou inicie o worker de verificação manualmente ou por agendamento para classificar candidatos antes da aprovação. Respostas de acesso negado ou limite de requisições mantêm o item pendente. HTTP 410 no link de compartilhamento ou dois HTTP 404 consecutivos, separados pelo prazo de nova tentativa, removem o registro sem incluí-lo na lista negra; ele pode ser redescoberto. Falhas ambíguas de APIs, bloqueios e timeouts não são motivo de remoção. As requisições ainda expõem o IP de saída do servidor ao provedor.

## Inspeção e abertura pelo servidor
Na revisão autorizada e no catálogo, **Visualizar** abre um painel ampliado com a imagem, miniatura ou reprodução direta de vídeo quando disponível. Se o compartilhador retornar somente HTML, o cartão oferece a abertura da página pelo navegador isolado, quando instalado, ou o link original. Uma extensão ou MIME informado pelo provedor não transforma uma página de compartilhamento em link direto de mídia. O endereço original pode ser copiado ou aberto diretamente. Quando houver mídia direta ou miniatura fornecida pelo provedor, há também a opção de abertura pelo servidor. É um streaming manual, sem cache ou armazenamento em disco, limitado a 128 MiB por resposta, duas conexões simultâneas no total e uma por provedor. A transmissão usa HTTPS, destino de provedor permitido, resolução IPv4 pública, sem redirecionamentos, sem encaminhar cookies, sem reexecutar HTML ou JavaScript, e respeita suspensões do provedor. Apenas MIME de foto/vídeo suportado é aceito. A opção de transmissão direta não é proxy de HTML. Para páginas completas, utilize o navegador isolado abaixo. O tráfego manual pelo servidor consome sua banda de internet.

## Navegador isolado (opcional)

Para abrir a página completa no servidor, instale o visualizador separado após instalar o SpiderPics:

~~~bash
bash install-viewer.sh
~~~

Requer Docker Compose, curl e acesso à internet para a construção da imagem. Não utiliza API paga nem publica porta adicional. Chromium e Playwright rodam sem root, com sandbox habilitado, filesystem de container somente leitura, perfil temporário em memória, rede isolada e relay HTTPS restrito a provedores e CDNs permitidos. A comunicação com o SpiderPics usa um socket Unix privado. O perfil seccomp oficial é obtido no instalador; uma falha de sandbox não é contornada.

Nos itens autorizados, use **Abrir página pelo servidor**. O Chromium executa o HTML, JavaScript e recursos da página; o navegador do usuário recebe quadros de imagem e envia cliques, rolagem e teclas de navegação. Há uma sessão por vez, encerrada manualmente, após dois minutos de inatividade ou vinte minutos de duração máxima. Não há downloads de arquivos, perfil persistente, login automático, nem armazenamento de imagens ou vídeos em disco. Recursos de origens não permitidas podem não aparecer, e bloqueios do provedor são respeitados. A visualização por quadros não transmite áudio e não substitui um player de vídeo. Para reprodução normal, mantenha a abertura direta ou transmissão de mídia direta.

Os serviços auxiliares ficam aguardando solicitações, mas o navegador só é iniciado por ação manual. A atualização padrão também atualiza o visualizador quando ele já estiver instalado. Para interromper o serviço auxiliar:

~~~bash
cd /opt/spiderpics-app/viewer
docker compose -p spiderpics-viewer down
~~~

## Worker de verificação

Na visão geral, **Iniciar verificação** inicia um worker independente da descoberta. Ele prioriza candidatos elegíveis aguardando verificação antes da revisão e também consulta itens aprovados que chegaram ao prazo de reverificação, um por vez, com o mesmo intervalo aleatório configurado para buscas, mas relógio independente. O intervalo é salvo antes da consulta e atualizado após a resposta. O worker ignora provedores suspensos e continua nos demais. Bloqueio de acesso (401/403/451 ou página explícita de login/CAPTCHA) suspende a verificação do provedor por 24 horas; limite de requisições (429) por 1 hora, ou pelo prazo maior anunciado em Retry-After. Os dois prazos são configuráveis. O bloqueio abrange aliases do mesmo provedor e também verificações individuais. Ao terminar os itens elegíveis, o worker para; retoma no próximo ciclo agendado ou por ação manual. A descoberta via Guard mantém suas próprias regras.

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
