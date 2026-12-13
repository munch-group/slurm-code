# slurm-code

Command line tool for launching VS Code on a SLURM compute node

Documentation: https://munch-group.org/slurm-code

## Installation

```bash
pixi workspace channel add munch-group
pixi add slurm-code
```

or `conda install -c munch-group slurm-code`, or
`pip install slurm-code`.

## Development

```bash
pixi install     # create the development environment
pixi run test    # run the tests
pixi run lint    # lint code and notebooks
pixi run api     # build the API reference and the docs site
pixi run bump    # bump the version (see pyproject.toml for options)
```

## Template

This project was created from the
[munch-group library template](https://github.com/munch-group/munch-group-library)
with [Copier](https://copier.readthedocs.io). Template updates arrive as pull
requests from the "Template update" workflow. To update by hand:

```bash
pixi exec copier update
```

Do not edit `.copier-answers.yml` by hand.

## Notes

Wish list:

- profiles
- github cloning
- pixi init

```bash
python -m ipykernel install --user --name myenv --display-name "Python (myenv)"
```
