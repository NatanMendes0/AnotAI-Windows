# AnotAI para Windows

Grave uma reunião, escreva notas e consulte o que foi dito em português. O microfone aparece como **Eu** e o som reproduzido pelo computador aparece como **Outros**. Cada fonte tem seu próprio WAV e seus próprios trechos de transcrição. O aplicativo também funciona como um bloco de notas com a captura desativada.

## Baixar e abrir

1. Abra a execução verde mais recente de **Build Windows**. Em **Artifacts**, baixe **AnotAI-windows-x64-v1.0.0.zip** (ou a versão mais recente). O download de artefatos do Actions requer login no GitHub. As versões marcadas com tag também ficam em Releases. [GitHub Actions](https://github.com/NatanMendes0/AnotAI-Windows/actions/workflows/build-windows.yml) · [Releases](https://github.com/NatanMendes0/AnotAI-Windows/releases)
2. No Explorador, clique com o botão direito no ZIP, escolha **Extrair tudo** e abra **AnotAI.exe** dentro da pasta extraída. Mantenha a pasta **_internal** ao lado do executável.
3. Use Windows 10 ou 11 x64 com o Microsoft Edge WebView2 Runtime. O pacote inclui Python, o motor Whisper para CPU e o modelo **Base multilíngue**. A primeira transcrição em português pode ser feita offline. [WebView2 Runtime da Microsoft](https://developer.microsoft.com/microsoft-edge/webview2/)

## Primeiro teste com áudio

1. Em **Configurações → Gravação**, escolha o microfone e a saída que você usa na chamada. O botão de permissão abre o ajuste de microfone do Windows. Em um computador corporativo, o administrador pode controlar o acesso de aplicativos de desktop ao microfone.
2. Clique em **Nova reunião**. Fale uma frase no microfone, reproduza outra frase nos fones e escreva uma anotação. Os dois medidores devem reagir às fontes correspondentes.
3. Clique em **Pausar**, depois em **Retomar** e **Parar**. O tempo pausado fica fora da gravação. Aguarde a conclusão da transcrição e confira **Eu** e **Outros** no painel direito.
4. No menu **⋯ → Abrir pasta da reunião**, confira os WAVs e os arquivos Markdown. Feche e reabra o app para conferir a nota e a transcrição. Se o som aparecer nas duas faixas, use fones ou o cancelamento de eco oferecido pelo dispositivo.

**Reunião sem gravar** abre uma nota em branco e permite experimentar a biblioteca e o resumo sem dispositivos de áudio.

## Biblioteca, transcrição e IA

- **Biblioteca**. O padrão é a pasta **Documents\AnotAI** do perfil do usuário. Cada subpasta de **meetings** contém **meeting.json**, **notes.md**, **transcript.md**, **enhanced.md** e as faixas capturadas. Busca, categorias, títulos editáveis, notas rápidas no controle flutuante e exportação em Markdown estão disponíveis pela janela principal.
- **Trazer reuniões do Mac**. Copie a raiz da biblioteca para o PC, incluindo a pasta **meetings**, os arquivos de categorias e modelos e **assistant-conversations.json**, quando existirem. Em **Configurações → Geral → Abrir outra biblioteca**, selecione a raiz copiada. **Copiar para pasta vazia** leva a biblioteca atual a outro local e preserva a origem. A opção de excluir uma reunião move a pasta para **Lixeira** dentro da biblioteca.
- **Transcrição**. O padrão é Whisper Base local com idioma português. Outros modelos multilíngues podem ser baixados nas configurações. A opção de nuvem envia os trechos ao provedor selecionado (Groq, OpenAI ou OpenRouter). A reserva local usa o modelo instalado se houver falha. **Retranscrever áudio** reaproveita os WAVs e substitui a transcrição depois de concluir as duas faixas.
- **Resumo e conversa**. Os seis modelos do AnotAI vêm incluídos e é possível criar modelos personalizados. Em **Modelos de IA**, configure Groq, Gemini, Anthropic, OpenAI/compatíveis ou Ollama. As chaves aceitam uma por linha e ficam protegidas pela conta do Windows via DPAPI. O resumo automático começa desligado. No modo Automático sem provedor, **Gerar resumo** organiza as notas e trechos localmente. A aba **Prompt** permite copiar a solicitação completa.
- **Assistente IA**. A aba da reunião usa as notas e a transcrição daquela reunião. O assistente da biblioteca mantém conversas e rascunhos separados e seleciona até quatro reuniões como contexto. Esses textos são enviados ao provedor configurado quando se faz uma pergunta. Ollama pode rodar no próprio PC.
- **Atalhos**. **Ctrl+N** cria uma reunião de texto, **Ctrl+Shift+N** abre uma nova conversa, **Ctrl+,** abre as configurações e **Ctrl++**, **Ctrl+-**, **Ctrl+0** ajustam o zoom.

## MCP e diagnóstico

Para um cliente MCP de desktop, configure o caminho absoluto de **AnotAI-cli.exe** e o argumento **--mcp**. Com a janela aberta, ative **Configurações → Servidor MCP**. O CLI encaminhará os pedidos para a gravação e a biblioteca da janela. Com o aplicativo fechado, o CLI abre a biblioteca diretamente.

O servidor local oferece 15 ferramentas de reuniões, notas, categorias e gravação, além de recursos e prompts. O endpoint Streamable HTTP é **http://127.0.0.1:4041/mcp**. Copie o token Bearer pelas configurações. O mesmo servidor fornece **/openapi.json** e **POST /api/tools/{nome}**. A porta é configurável e o token é renovado a cada início do servidor.

No PowerShell, dentro da pasta extraída, estes comandos verificam a instalação ou transcrevem um WAV PCM mono de 16 kHz.

~~~powershell
.\AnotAI-cli.exe --version
.\AnotAI-cli.exe --selftest
.\AnotAI-cli.exe --transcribe "C:\Reunioes\mic.wav"
~~~

## Compilar e publicar

O workflow roda em um runner Windows x64 nos pushes em **main** e nas branches **codex/**, nos pull requests para **main**, em tags **vX.Y.Z** e pelo botão **Run workflow**. Ele executa os testes, compila uma revisão fixa do whisper.cpp, verifica o modelo multilíngue e empacota os dois executáveis com PyInstaller. Depois da extração, verifica a versão, transcreve uma amostra falada offline e abre a interface WebView2 para criar e salvar uma nota. O ZIP fica disponível por 30 dias no Actions.

Para publicar uma versão estável, ajuste **VERSION** em **anotai/__init__.py** e envie uma tag correspondente (por exemplo, **v1.0.0**). O job de release publica o mesmo ZIP aprovado nos testes. **Configurações → Atualizações** consulta essas releases e verifica o SHA-256 fornecido pelo GitHub antes de instalar.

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
