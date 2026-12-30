#!/bin/zsh 
# Andrew Waldrum
#

FANCYDIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )
# TODO check and set AZ
  
export PATH=${PATH}:${FANCYDIR}/bin
export PYTHONPATH=$PYTHONPATH:$FANCYDIR
