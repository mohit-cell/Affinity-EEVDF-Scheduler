// SPDX-License-Identifier: GPL-2.0-only
#include <assert.h>
#include <stdio.h>
#include "policy.h"

int main(void)
{
	/* A 200-weight task consumes half as much virtual time per millisecond. */
	assert(virtual_service(1000000, 200) == 500000);
	assert(virtual_service(1000000, 100) == 1000000);
	/* An earlier deadline can belong to an ineligible task: v=10,w=200
	 * has d=60 for q=100; v=0,w=100 has d=100. Only v=0 is eligible. */
	long long avg = average_offset(10 * 200, 300);
	assert(avg == 6 && 10 > avg && 0 <= avg);
	assert(10 + virtual_service(100, 200) < virtual_service(100, 100));
	assert(average_offset(-11, 4) == -3);
	assert(translate_time(90, 100, 500, 20) == 490);
	assert(translate_time(1, 100, 500, 20) == 480);
	assert(translate_time(150, 100, 500, 20) == 520);
	assert(placement_cost(1, 0, 0, 2) < placement_cost(0, 1, 0, 2));
	assert(placement_cost(4, 0, 0, 2) > placement_cost(0, 1, 0, 2));
	assert(placement_cost(0, 1, 0, 0) == placement_cost(0, 0, 0, 0));
	puts("policy arithmetic: passed");
}
