

def test_pede_cadastro_marca_o_formulario_sem_levar_o_texto():
    """10/12/2026: o espelho marca a mensagem da Celeste que pede nome completo e CPF (o 'formulário' da eficiência por rodada)."""
    from celeste.jobs.espelho import pede_cadastro
    assert pede_cadastro("Perfeito! Para eu reservar o horário, me informa o seu nome completo e o seu CPF, por gentileza?")
    assert pede_cadastro("Por gentileza, poderia me informar os dados abaixo?\nNome completo\nCPF\nData de nascimento")
    assert not pede_cadastro("Me passa o CPF do Thiago, por favor, para eu localizar o cadastro dele?")
    assert not pede_cadastro(None)
