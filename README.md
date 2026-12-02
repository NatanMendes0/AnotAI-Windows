# anotAI para Windows

Grave, transcreva e organize suas reuniões no Windows. O anotAI captura seu microfone e o áudio da chamada, que aparecem como **Eu** e **Outros**. Você pode escrever notas durante a gravação, transcrever com Whisper ou com um serviço na nuvem e usar IA para resumir e consultar as reuniões.

## Baixar e abrir

1. Abra a release mais recente e procure **AnotAI-windows-x64-vX.Y.Z-Setup.exe** em **Assets**. Quando disponível, execute o instalador e abra **anotAI** pelo menu Iniciar. [Baixar a versão mais recente](https://github.com/NatanMendes0/AnotAI-Windows/releases/latest)
2. Para usar a versão portátil, baixe **AnotAI-windows-x64-vX.Y.Z.zip**, escolha **Extrair tudo** e abra **AnotAI.exe**. Mantenha a pasta **_internal** ao lado do executável.
3. Use Windows 10 ou 11 x64 com o Microsoft Edge WebView2 Runtime. Na primeira abertura, escolha a pasta da biblioteca e revise as fontes de áudio. O pacote inclui Python, o motor Whisper para CPU e o modelo **Base multilíngue** para transcrever em português offline. [WebView2 Runtime da Microsoft](https://developer.microsoft.com/microsoft-edge/webview2/)

## Primeiro teste com áudio

1. Em **Configurações → Gravação**, escolha o microfone e a saída que você usa na chamada. O botão de permissão abre o ajuste de microfone do Windows. Em um computador corporativo, o administrador pode controlar o acesso de aplicativos de desktop ao microfone.
2. Clique em **Nova reunião**. Fale uma frase no microfone, reproduza outra frase nos fones e escreva uma anotação. Os dois medidores devem reagir às fontes correspondentes.
3. Clique em **Pausar**, depois em **Retomar** e **Parar**. O tempo pausado fica fora da gravação. Aguarde a conclusão da transcrição e confira **Eu** e **Outros** no painel direito.
4. Reabra a reunião e use **Retomar gravação** para acrescentar áudio e transcrição ao mesmo registro. No menu **⋯ → Abrir pasta no Explorador**, confira os WAVs e os arquivos Markdown. Durante a captura, o controle flutuante e as notas rápidas estão disponíveis ao alternar para outro aplicativo.

## Biblioteca, transcrição e IA

- **Biblioteca**. O padrão é a pasta **Documents\AnotAI** do perfil do usuário. Cada subpasta de **meetings** contém **meeting.json**, **notes.md**, **transcript.md**, **enhanced.md** e as faixas capturadas. Busca, categorias, títulos editáveis, notas rápidas no controle flutuante e exportação em Markdown estão disponíveis pela janela principal.
- **Trazer reuniões do Mac**. Copie a raiz da biblioteca para o PC e selecione **Configurações → Geral → Alterar pasta… → Importar biblioteca existente**. O histórico existente é preservado e versões conflitantes ficam em **Backups de migração**. **Exportar** salva o resumo, as notas e a transcrição em um arquivo `.md`.
- **Transcrição**. O padrão é Whisper Base local com idioma português. Outros modelos multilíngues podem ser baixados nas configurações. A opção de nuvem envia os trechos ao provedor selecionado (Groq, OpenAI ou OpenRouter). A reserva local usa o modelo instalado se houver falha. **Retranscrever áudio** reaproveita os WAVs e substitui a transcrição depois de concluir as duas faixas.
- **Resumo e conversa**. Os seis modelos do anotAI vêm incluídos. Em **Modelos de IA**, configure Groq, Gemini, Anthropic, OpenAI e compatíveis ou Ollama. As chaves aceitam uma por linha e ficam protegidas pela conta do Windows via DPAPI. A aba **Prompt para Resumo por IA** permite copiar as instruções junto com as notas e a transcrição.
- **Assistente IA**. **Perguntar à IA** usa o conteúdo da reunião aberta. O atalho **O que aconteceu nos últimos 5 min?** consulta apenas a transcrição disponível nesse intervalo. Use **Editar prompts rápidos** para personalizar a lista. O **Assistente geral** acessa a biblioteca via ferramentas MCP e salva conversas e rascunhos. Um provedor remoto recebe o texto usado como contexto. Ollama pode rodar no próprio PC.
- **Atalhos**. **Ctrl+N** inicia uma reunião, **Ctrl+.** para a gravação, **Ctrl+Shift+N** abre uma conversa e **Ctrl+,** abre as configurações. **Ctrl++**, **Ctrl+-** e **Ctrl+0** ajustam o zoom.

## MCP e diagnóstico

Para um cliente MCP de desktop, configure o caminho absoluto de **AnotAI-cli.exe** e o argumento **--mcp**. Com a janela aberta, ative **Configurações → Servidor MCP**. O CLI encaminhará os pedidos para a gravação e a biblioteca da janela. Com o aplicativo fechado, o CLI abre a biblioteca diretamente.

O servidor oferece 15 ferramentas para reuniões, notas, categorias e gravação, além de recursos e prompts. A configuração padrão usa **127.0.0.1:4041**, com Streamable HTTP em **/mcp**, SSE em **/sse** e especificação REST em **/openapi.json**. Na aba **Servidor MCP**, configure a porta, copie a configuração do cliente e consulte o token Bearer. Conexões de rede precisam de um token quando habilitadas.

No PowerShell, dentro da pasta extraída, estes comandos verificam a instalação ou transcrevem um WAV PCM mono de 16 kHz.

~~~powershell
.\AnotAI-cli.exe --version
.\AnotAI-cli.exe --selftest
.\AnotAI-cli.exe --mcp-test
.\AnotAI-cli.exe --enhance-test
.\AnotAI-cli.exe --mictest
.\AnotAI-cli.exe --transcribe "C:\Reunioes\mic.wav"
~~~

## Compilar e publicar

O workflow roda em um runner Windows x64 nos pushes em **main** e nas branches **codex/**, nos pull requests para **main**, em tags **vX.Y.Z** e pelo botão **Run workflow**. Ele empacota os executáveis com PyInstaller e gera o instalador com Inno Setup. Os testes conferem a transcrição offline, a abertura do WebView2 em **Antes de gravar** e a atualização sobre a versão anterior com dados salvos. O ZIP e o instalador ficam disponíveis por 30 dias no Actions.

Para publicar uma versão estável, ajuste **VERSION** em **anotai/__init__.py** e envie uma tag correspondente. O job de release publica o ZIP e o instalador aprovados nos testes. **Configurações → Atualizações** consulta essas releases e verifica o SHA-256 do ZIP fornecido pelo GitHub antes de instalar.

Para desenvolver no Windows, use Python 3.11 x64.

~~~powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python launch.py
.\.venv\Scripts\python -m unittest discover -s tests -v
~~~

Ao executar pelo código-fonte, instale **whisper-cli** no PATH e baixe um modelo pela interface para habilitar a transcrição local.

## Origem e licença

O formato da biblioteca, os modelos de notas, o ícone e o fluxo de reuniões vêm do AnotAI para macOS. O port adota a pilha Windows do Muesli e adapta seu atualizador. As licenças do aplicativo, do whisper.cpp e dos pesos Whisper acompanham o pacote. [AnotAI para macOS](https://github.com/NatanMendes0/AnotAI-macos) · [Muesli para Windows](https://github.com/NatanMendes0/muesli-windows) · [whisper.cpp](https://github.com/ggml-org/whisper.cpp) · [Licença MIT](LICENSE)
