// Serializa o trabalho por chave: mensagens do mesmo telefone saem em ordem, uma de cada vez; telefones diferentes seguem em paralelo.
export function criarFila() {
  const caudas = new Map();
  return function enfileirar(chave, tarefa) {
    const anterior = caudas.get(chave) ?? Promise.resolve();
    const atual = anterior.then(() => tarefa());
    const cauda = atual.catch(() => {}); // uma tarefa que falha não trava as próximas
    caudas.set(chave, cauda);
    cauda.then(() => {
      if (caudas.get(chave) === cauda) caudas.delete(chave);
    });
    return atual;
  };
}
